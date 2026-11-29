"""Tests for pure repository identity and uniqueness checks."""

import unittest

from llmtool.project_identity import (
    DeviceInode,
    RepositoryIdentity,
    check_identity_uniqueness,
    verify_repository_identity,
)
from llmtool.trust import TrustError


def _recorded(
    *,
    host: str = "github.com",
    repository_id: int = 101,
    slug: str = "Example/Project",
    canonical_device: int = 10,
    canonical_inode: int = 200,
    git_device: int = 10,
    git_inode: int = 201,
) -> RepositoryIdentity:
    return RepositoryIdentity(
        host=host,
        repository_id=repository_id,
        slug=slug,
        canonical_root=DeviceInode(device=canonical_device, inode=canonical_inode),
        git_dir=DeviceInode(device=git_device, inode=git_inode),
    )


def _observed(
    *,
    host: str = "github.com",
    repository_id: int = 101,
    slug: str = "Example/Project",
    canonical_device: int = 10,
    canonical_inode: int = 200,
    git_device: int = 10,
    git_inode: int = 201,
) -> dict[str, object]:
    return {
        "host": host,
        "repository_id": repository_id,
        "slug": slug,
        "canonical_root": {"device": canonical_device, "inode": canonical_inode},
        "git_dir": {"device": git_device, "inode": git_inode},
    }


class ProjectIdentityTest(unittest.TestCase):
    def _assert_error(self, code: str, fn, *args) -> None:
        with self.assertRaises(TrustError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)

    def test_verify_repository_identity_passes_and_folds_ascii_case(self) -> None:
        recorded = _recorded(slug="Example/Project")
        self.assertTrue(verify_repository_identity(recorded, _observed(slug="Example/Project")))
        self.assertTrue(verify_repository_identity(recorded, _observed(slug="example/project")))
        self.assertTrue(verify_repository_identity(recorded, _observed(slug="EXAMPLE/PROJECT")))

    def test_verify_repository_identity_accepts_nested_trust_shape(self) -> None:
        recorded = {
            "repository_identity": {"host": "github.com", "repository_id": 101},
            "root_identity": {
                "canonical_root": {"device": 10, "inode": 200},
                "git_dir": {"device": 10, "inode": 201},
            },
            "repository": {"slug": "Example/Project"},
        }
        self.assertTrue(verify_repository_identity(recorded, _observed(slug="example/project")))

    def test_verify_repository_identity_invalid_recorded_schema(self) -> None:
        observed = _observed()
        invalid_recorded_cases = [
            None,
            {},
            _recorded(host="github.example.invalid"),
            _recorded(host=""),
            _recorded(repository_id=0),
            _recorded(repository_id=True),
            _recorded(slug="invalid slug"),
            _recorded(slug="example/.."),
            _recorded(canonical_device=-1),
            {
                "host": "github.com",
                "repository_id": 101,
                "slug": "Example/Project",
                "canonical_root": None,
                "git_dir": {"device": 10, "inode": 201},
            },
        ]
        for recorded in invalid_recorded_cases:
            with self.subTest(recorded=recorded):
                self._assert_error("TRUST_SCHEMA_INVALID", verify_repository_identity, recorded, observed)

    def test_verify_repository_identity_root_stale_n22(self) -> None:
        recorded = _recorded()
        stale_cases = [
            _observed(canonical_device=11),
            _observed(canonical_inode=999),
            _observed(git_device=11),
            _observed(git_inode=999),
        ]
        for observed in stale_cases:
            with self.subTest(observed=observed):
                self._assert_error("PROJECT_ROOT_STALE", verify_repository_identity, recorded, observed)

    def test_verify_repository_identity_identity_stale_n23(self) -> None:
        recorded = _recorded(slug="Example/Project", repository_id=101)
        stale_cases = [
            _observed(repository_id=102),
            _observed(slug="Example/Other"),
            _observed(slug="Other/Project"),
            _observed(host="github.example.invalid"),
        ]
        for observed in stale_cases:
            with self.subTest(observed=observed):
                self._assert_error("PROJECT_IDENTITY_STALE", verify_repository_identity, recorded, observed)

    def test_verify_repository_identity_unverified_n24(self) -> None:
        recorded = _recorded()
        incomplete_cases = [
            None,
            {},
            {**_observed(), "host": None},
            {**_observed(), "host": ""},
            {**_observed(), "repository_id": None},
            {**_observed(), "repository_id": 0},
            {**_observed(), "repository_id": -1},
            {**_observed(), "repository_id": True},
            {**_observed(), "slug": None},
            {**_observed(), "slug": "invalid slug"},
            {**_observed(), "slug": "example/.."},
            {**_observed(), "canonical_root": None},
            {**_observed(), "canonical_root": {"device": 10}},
            {**_observed(), "canonical_root": {"device": -1, "inode": 200}},
            {**_observed(), "git_dir": {"device": 10, "inode": False}},
        ]
        for observed in incomplete_cases:
            with self.subTest(observed=observed):
                self._assert_error("PROJECT_IDENTITY_UNVERIFIED", verify_repository_identity, recorded, observed)

    def test_check_identity_uniqueness_passes(self) -> None:
        self.assertTrue(check_identity_uniqueness([]))
        first = _recorded(repository_id=101, slug="Example/Alpha")
        second = _recorded(repository_id=102, slug="Example/Beta")
        self.assertTrue(check_identity_uniqueness([first]))
        self.assertTrue(check_identity_uniqueness([first, second]))

    def test_check_identity_uniqueness_collision_n26(self) -> None:
        first = _recorded(repository_id=101, slug="Example/Alpha")
        same_id = _recorded(repository_id=101, slug="Example/Beta")
        same_slug_exact = _recorded(repository_id=102, slug="Example/Alpha")
        same_slug_case = _recorded(repository_id=103, slug="example/alpha")

        for pair in ([first, same_id], [first, same_slug_exact], [first, same_slug_case]):
            with self.subTest(pair=pair):
                self._assert_error("PROJECT_IDENTITY_COLLISION", check_identity_uniqueness, pair)

    def test_check_identity_uniqueness_unverified_n27(self) -> None:
        first = _recorded(repository_id=101, slug="Example/Alpha")
        unreadable_cases = [
            None,
            "not-a-list",
            [first, None],
            [first, {}],
            [first, {"host": "github.com", "repository_id": 102}],
            [first, {"host": "github.com", "repository_id": True, "slug": "Example/Beta"}],
            [first, {"host": "github.com", "repository_id": 102, "slug": "bad slug"}],
        ]
        for identities in unreadable_cases:
            with self.subTest(identities=identities):
                self._assert_error("PROJECT_UNIQUENESS_UNVERIFIED", check_identity_uniqueness, identities)


if __name__ == "__main__":
    unittest.main()
