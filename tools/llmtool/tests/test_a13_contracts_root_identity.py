"""Cumulative A13 guard: root-identity observation and root uniqueness agree.

``project_root_stat`` observes the ``(device, inode)`` identity of a project
root and its ``.git`` directory from the real filesystem.  ``project_root_
uniqueness`` refuses two projects whose roots are equal or nested, working
only on identity chains that the caller supplies.  Each module has its own
unit tests, but nothing checked that identities observed from real
directories and the uniqueness check agree with each other.  This module
adds that cumulative check.

Every expected value here is derived from what the test itself observed or
built: chains are walked from each tree up to the real filesystem root with
``os.lstat`` by hand, and the recorded identities handed to the comparison
come from the observation of the same tree.  The only names taken from the
modules under test are their public API: the observation and comparison
functions, the uniqueness check, the two exception classes and the fixed
refusal codes.

Run under the standard-library runner, offline, with no real home
directory; all file access stays inside temporary directories that the
tests remove.
"""

import os
import shutil
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PACKAGE_DIR = os.path.dirname(_HERE)
sys.path.insert(0, _PACKAGE_DIR)

import llmtool.project_root_stat as root_stat
import llmtool.project_root_uniqueness as uniqueness


class RootIdentityContract(unittest.TestCase):
    # -- setup and helpers --------------------------------------------------

    # The modules under test never read the environment, but point the
    # home at the temporary directory anyway so that nothing can ever
    # touch the user's real home directory.
    _HOME_KEYS = ("HOME", "USERPROFILE")

    def setUp(self):
        self._saved_home = {key: os.environ.get(key)
                            for key in self._HOME_KEYS}
        self.base = tempfile.mkdtemp(prefix="llmtool-a13-")
        for key in self._HOME_KEYS:
            os.environ[key] = self.base

    def tearDown(self):
        for key, value in self._saved_home.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if self.base is not None and os.path.exists(self.base):
            shutil.rmtree(self.base, ignore_errors=True)
            self.base = None

    def make_project(self, name):
        """Create ``<base>/proj/<name>`` with ``.git`` and ``ws`` dirs."""
        root = os.path.join(self.base, "proj", name)
        os.makedirs(os.path.join(root, ".git"))
        os.makedirs(os.path.join(root, "ws"))
        return root

    def observe(self, root):
        return root_stat.observe_root_identity(root)

    def observe_and_verify(self, root):
        """Observe a root and fail loudly if observation itself refuses."""
        observed = self.observe(root)
        self.assertIsInstance(observed, dict)
        self.assertEqual(set(observed), {"canonical_root", "git_dir"})
        for part in observed.values():
            self.assertIsInstance(part, dict)
            self.assertEqual(set(part), {"device", "inode"})
        return observed

    @staticmethod
    def pair(identity):
        """The ``(device, inode)`` pair the uniqueness module consumes."""
        return (identity["device"], identity["inode"])

    def chain_up_to_root(self, root, stop_at_fs_root=False):
        """Walk from ``root`` up to the filesystem root, lstat by hand.

        Returns ``(spelling, chain)`` where the chain starts with the root's
        own pair and ends with the pair observed at the filesystem root.
        ``stop_at_fs_root=True`` drops that final pair, producing the
        truncated form.
        """
        pairs = []
        path = os.path.normpath(root)
        while True:
            stat_result = os.lstat(path)
            pairs.append((stat_result.st_dev, stat_result.st_ino))
            parent = os.path.dirname(path)
            if parent == path:
                break
            path = parent
        if stop_at_fs_root:
            pairs = pairs[:-1]
        return (root, tuple(pairs))

    def filesystem_root_pair(self, base=None):
        path = os.path.normpath(base or self.base)
        while True:
            stat_result = os.lstat(path)
            parent = os.path.dirname(path)
            if parent == path:
                return (stat_result.st_dev, stat_result.st_ino)
            path = parent

    def project_entry(self, root):
        """One project, built from chains this test itself walked."""
        return {
            "canonical_root": self.chain_up_to_root(root),
            "workspace_root": self.chain_up_to_root(os.path.join(root, "ws")),
        }

    def expect_code(self, exc_type, code, func, *args):
        with self.assertRaises(exc_type) as context:
            func(*args)
        self.assertEqual(context.exception.code, code)

    def refusal_exposes_only_code(self, exc_type, func, components, *args):
        """A refusal carries no path or number from the input.

        ``components`` names every path component the call under test used.
        The only detail of the refusal is the fixed code: the raised message
        contains no digit and none of those components, the exception keeps
        exactly the arguments it was built with, and it exposes no state
        beyond ``code``.
        """
        try:
            func(*args)
        except exc_type as raised:
            self.assertEqual(raised.args, (raised.code,))
            message = str(raised)
            self.assertFalse(
                any(ch.isdigit() for ch in message),
                "refusal message carries a number from the input",
            )
            for component in components:
                self.assertNotIn(component, message)
            detail_names = [
                name for name in vars(raised)
                if not name.startswith("_") and name != "code"
            ]
            self.assertEqual(
                detail_names, [],
                "exception exposes details beyond the fixed code",
            )
            return raised
        self.fail("%s did not refuse" % exc_type.__name__)

    # -- 1. the observed identity equals the first pair of the chain -------

    def test_observed_root_equals_first_pair_of_chain(self):
        for name in ("alpha", "beta"):
            root = self.make_project(name)
            observed = self.observe_and_verify(root)
            spelling, chain = self.chain_up_to_root(root)
            self.assertEqual(spelling, os.path.normpath(root))
            self.assertEqual(
                self.pair(observed["canonical_root"]), chain[0],
                "observed root pair must equal the first pair of the chain",
            )
            git_dir = os.path.join(root, ".git")
            self.assertEqual(
                self.pair(observed["git_dir"]),
                (os.lstat(git_dir).st_dev, os.lstat(git_dir).st_ino),
            )

    # -- 2. the uniqueness relations stated in its own docstring -----------

    def test_separate_roots_pass(self):
        first = self.make_project("alpha")
        second = self.make_project("beta")
        projects = {
            "alpha": self.project_entry(first),
            "beta": self.project_entry(second),
        }
        # Two projects whose roots are separate directories pass.
        uniqueness.require_unique_roots(projects, self.filesystem_root_pair())

    def test_nested_root_is_refused_as_collision(self):
        outer = self.make_project("alpha")
        os.makedirs(os.path.join(outer, "sub"))
        inner = os.path.join(outer, "sub")
        os.makedirs(os.path.join(inner, ".git"))
        os.makedirs(os.path.join(inner, "ws"))
        projects = {
            "alpha": self.project_entry(outer),
            "inner": self.project_entry(inner),
        }
        # A project whose root is inside another project is refused as a
        # collision.
        self.expect_code(
            uniqueness.ProjectRootUniquenessError,
            uniqueness.PROJECT_IDENTITY_COLLISION,
            uniqueness.require_unique_roots,
            projects,
            self.filesystem_root_pair(),
        )

    def test_two_spellings_of_one_directory_collide(self):
        root = self.make_project("gamma")
        # One directory reached through two different spellings: a
        # symlinked directory in the path above the root, so that
        # ``<base>/glink/gamma`` spells the very same directory as
        # ``<base>/proj/gamma``.
        link = os.path.join(self.base, "glink")
        os.symlink(os.path.join(self.base, "proj"), link)
        spelling = os.path.join(link, "gamma")
        # The two spellings do not contain each other as path strings.
        self.assertNotIn(root, os.path.normpath(spelling))
        self.assertNotIn(os.path.normpath(spelling), root)
        projects = {
            "gamma": self.project_entry(root),
            "spelling": self.project_entry(spelling),
        }
        # The two canonical chains this test walked start with the same
        # (device, inode) pair because they are one and the same
        # directory.
        self.assertEqual(
            projects["gamma"]["canonical_root"][1][0],
            projects["spelling"]["canonical_root"][1][0],
        )
        # ... and the uniqueness module refuses it as a collision.
        self.expect_code(
            uniqueness.ProjectRootUniquenessError,
            uniqueness.PROJECT_IDENTITY_COLLISION,
            uniqueness.require_unique_roots,
            projects,
            self.filesystem_root_pair(),
        )

    # -- 3. a chain cut short is unverified, never a collision -------------

    def test_truncated_chain_is_unverified_not_collision(self):
        root = self.make_project("delta")
        spelling, chain = self.chain_up_to_root(root, stop_at_fs_root=True)
        truncated = {
            "canonical_root": (spelling, chain),
            "workspace_root": self.chain_up_to_root(os.path.join(root, "ws")),
        }
        complete = self.project_entry(root)
        for left, right in ((complete, truncated), (truncated, complete)):
            projects = {"one": left, "two": right}
            # The same data would collide if the truncated chain were
            # trusted, so an unverified refusal proves the truncation was
            # noticed before any comparison.
            self.expect_code(
                uniqueness.ProjectRootUniquenessError,
                uniqueness.PROJECT_UNIQUENESS_UNVERIFIED,
                uniqueness.require_unique_roots,
                projects,
                self.filesystem_root_pair(),
            )
            self.refusal_exposes_only_code(
                uniqueness.ProjectRootUniquenessError,
                uniqueness.require_unique_roots,
                (self.base, "proj", "delta", "ws"),
                projects,
                self.filesystem_root_pair(),
            )

    # -- 4. the recorded-identity relation of the root-stat module ---------

    def test_recorded_identity_equal_for_same_tree(self):
        root = self.make_project("alpha")
        recorded = self.observe_and_verify(root)
        # An identity observed from a tree compares equal for that tree.
        self.assertEqual(
            root_stat.compare_root_identity(root, recorded), recorded,
        )

    def test_recorded_identity_stale_for_another_tree(self):
        first = self.make_project("alpha")
        second = self.make_project("beta")
        recorded = self.observe_and_verify(first)
        # ... and is refused as stale for another tree.
        self.expect_code(
            root_stat.ProjectRootStatError,
            root_stat.PROJECT_ROOT_STALE,
            root_stat.compare_root_identity,
            second,
            recorded,
        )

    def test_recorded_identity_stale_after_root_replaced(self):
        root = self.make_project("delta")
        recorded = self.observe_and_verify(root)
        old_root_pair = self.pair(recorded["canonical_root"])
        # The replacement is built at a sibling path while the old root
        # still exists, so the test can verify with its own observation
        # that it is a genuinely new directory: two live directories
        # always carry different identities.
        replacement = os.path.join(self.base, "replacement")
        os.makedirs(os.path.join(replacement, ".git"))
        new_root_pair = (
            os.lstat(replacement).st_dev,
            os.lstat(replacement).st_ino,
        )
        self.assertNotEqual(
            new_root_pair, old_root_pair,
            "the replacement must be a genuinely new directory",
        )
        # Now replace the root directory with the new one at the same
        # path, and verify that the path carries the new identity.
        shutil.rmtree(root)
        os.replace(replacement, root)
        self.assertEqual(
            (os.lstat(root).st_dev, os.lstat(root).st_ino),
            new_root_pair,
            "the same path must now carry the new directory's identity",
        )
        self.expect_code(
            root_stat.ProjectRootStatError,
            root_stat.PROJECT_ROOT_STALE,
            root_stat.compare_root_identity,
            root,
            recorded,
        )

    # -- 5. no refusal carries a path or a number from the input -----------

    def test_stat_refusals_expose_only_the_code(self):
        root = self.make_project("alpha")
        recorded = self.observe_and_verify(root)
        components = (self.base, "proj", "alpha", "beta", ".git", "ws")

        self.refusal_exposes_only_code(
            root_stat.ProjectRootStatError,
            root_stat.observe_root_identity,
            components,
            os.path.join(root, "missing"),
        )
        self.refusal_exposes_only_code(
            root_stat.ProjectRootStatError,
            root_stat.observe_root_identity,
            components,
            os.path.join(root, "ws"),
        )
        self.refusal_exposes_only_code(
            root_stat.ProjectRootStatError,
            root_stat.observe_root_identity,
            components,
            "",
        )
        self.refusal_exposes_only_code(
            root_stat.ProjectRootStatError,
            root_stat.compare_root_identity,
            components,
            root,
            "not a record",
        )
        self.refusal_exposes_only_code(
            root_stat.ProjectRootStatError,
            root_stat.compare_root_identity,
            components,
            os.path.join(root, "missing"),
            recorded,
        )
        other = self.make_project("beta")
        other_recorded = self.observe_and_verify(other)
        self.refusal_exposes_only_code(
            root_stat.ProjectRootStatError,
            root_stat.compare_root_identity,
            components,
            root,
            other_recorded,
        )

    def test_uniqueness_refusals_expose_only_the_code(self):
        first = self.make_project("alpha")
        second = self.make_project("beta")
        fs_root = self.filesystem_root_pair()
        components = (self.base, "proj", "alpha", "beta", "sub", "ws")

        spelling, chain = self.chain_up_to_root(first, stop_at_fs_root=True)
        truncated = {
            "canonical_root": (spelling, chain),
            "workspace_root": self.chain_up_to_root(os.path.join(first, "ws")),
        }
        self.refusal_exposes_only_code(
            uniqueness.ProjectRootUniquenessError,
            uniqueness.require_unique_roots,
            components,
            {"one": self.project_entry(first), "two": truncated},
            fs_root,
        )

        os.makedirs(os.path.join(first, "sub"))
        inner = os.path.join(first, "sub")
        os.makedirs(os.path.join(inner, ".git"))
        os.makedirs(os.path.join(inner, "ws"))
        self.refusal_exposes_only_code(
            uniqueness.ProjectRootUniquenessError,
            uniqueness.require_unique_roots,
            components,
            {"alpha": self.project_entry(first),
             "inner": self.project_entry(inner)},
            fs_root,
        )

        projects = {
            "alpha": self.project_entry(first),
            "beta": self.project_entry(second),
        }
        projects["alpha"]["workspace_root"] = (
            os.path.join(first, "ws"),
            ("not", "pairs"),
        )
        self.refusal_exposes_only_code(
            uniqueness.ProjectRootUniquenessError,
            uniqueness.require_unique_roots,
            components,
            projects,
            fs_root,
        )


def main():
    unittest.main()


if __name__ == "__main__":
    main()

