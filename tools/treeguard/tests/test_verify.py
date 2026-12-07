"""Unit tests for treeguard.verify (R3 worktree identity comparison)."""

import sys
import unittest
from pathlib import Path

TREEGUARD_ROOT = Path(__file__).resolve().parents[1]
if str(TREEGUARD_ROOT) not in sys.path:
    sys.path.insert(0, str(TREEGUARD_ROOT))

from treeguard.verify import (  # noqa: E402
    IdentityMismatch,
    VerifyError,
    VerifyResult,
    WorktreeIdentityFacts,
    verify_worktree_identity,
)


def _baseline_kwargs():
    return {
        "real_path": "/tmp/worktrees/task-1",
        "device_id": 100,
        "inode": 200,
        "owner_uid": 501,
        "mode": 0o755,
        "branch_name": "feat/example",
        "head_commit": "0123456789abcdef0123456789abcdef01234567",
        "lock_present": True,
        "record_digest": "sha256:00000000000000000000000000000000",
    }


class WorktreeIdentityFactsConstructionTests(unittest.TestCase):
    def test_valid_construction_stores_all_facts(self):
        kwargs = _baseline_kwargs()
        facts = WorktreeIdentityFacts(**kwargs)
        for field_name, expected in kwargs.items():
            self.assertEqual(getattr(facts, field_name), expected)

    def test_missing_each_fact_by_omission_raises_verify_error(self):
        expected_reasons = {
            "real_path": "MISSING_REAL_PATH",
            "device_id": "MISSING_DEVICE_ID",
            "inode": "MISSING_INODE",
            "owner_uid": "MISSING_OWNER_UID",
            "mode": "MISSING_MODE",
            "branch_name": "MISSING_BRANCH_NAME",
            "head_commit": "MISSING_HEAD_COMMIT",
            "lock_present": "MISSING_LOCK_PRESENT",
            "record_digest": "MISSING_RECORD_DIGEST",
        }
        for field_name, expected_reason in expected_reasons.items():
            with self.subTest(omitted=field_name):
                kwargs = _baseline_kwargs()
                del kwargs[field_name]
                with self.assertRaises(VerifyError) as ctx:
                    WorktreeIdentityFacts(**kwargs)
                self.assertEqual(ctx.exception.reason, expected_reason)
                self.assertEqual(ctx.exception.reason, ctx.exception.reason.upper())

    def test_none_for_each_fact_raises_verify_error(self):
        expected_reasons = {
            "real_path": "MISSING_REAL_PATH",
            "device_id": "MISSING_DEVICE_ID",
            "inode": "MISSING_INODE",
            "owner_uid": "MISSING_OWNER_UID",
            "mode": "MISSING_MODE",
            "branch_name": "MISSING_BRANCH_NAME",
            "head_commit": "MISSING_HEAD_COMMIT",
            "lock_present": "MISSING_LOCK_PRESENT",
            "record_digest": "MISSING_RECORD_DIGEST",
        }
        for field_name, expected_reason in expected_reasons.items():
            with self.subTest(none_field=field_name):
                kwargs = _baseline_kwargs()
                kwargs[field_name] = None
                with self.assertRaises(VerifyError) as ctx:
                    WorktreeIdentityFacts(**kwargs)
                self.assertEqual(ctx.exception.reason, expected_reason)

    def test_wrong_types_and_invalid_values_raise_verify_error(self):
        invalid_cases = [
            ("real_path", 123, "INVALID_REAL_PATH"),
            ("real_path", Path("/tmp/worktrees/task-1"), "INVALID_REAL_PATH"),
            ("real_path", "", "INVALID_REAL_PATH"),
            ("real_path", "   ", "INVALID_REAL_PATH"),
            ("device_id", "100", "INVALID_DEVICE_ID"),
            ("device_id", True, "INVALID_DEVICE_ID"),
            ("device_id", -1, "INVALID_DEVICE_ID"),
            ("inode", "200", "INVALID_INODE"),
            ("inode", False, "INVALID_INODE"),
            ("inode", -5, "INVALID_INODE"),
            ("owner_uid", "501", "INVALID_OWNER_UID"),
            ("owner_uid", True, "INVALID_OWNER_UID"),
            ("owner_uid", -1, "INVALID_OWNER_UID"),
            ("mode", "0755", "INVALID_MODE"),
            ("mode", False, "INVALID_MODE"),
            ("mode", -1, "INVALID_MODE"),
            ("branch_name", 42, "INVALID_BRANCH_NAME"),
            ("branch_name", "", "INVALID_BRANCH_NAME"),
            ("branch_name", "  ", "INVALID_BRANCH_NAME"),
            ("head_commit", 999, "INVALID_HEAD_COMMIT"),
            ("head_commit", "", "INVALID_HEAD_COMMIT"),
            ("lock_present", 1, "INVALID_LOCK_PRESENT"),
            ("lock_present", "true", "INVALID_LOCK_PRESENT"),
            ("record_digest", 12345, "INVALID_RECORD_DIGEST"),
            ("record_digest", "", "INVALID_RECORD_DIGEST"),
        ]
        for field_name, bad_value, expected_reason in invalid_cases:
            with self.subTest(field=field_name, bad_value=bad_value):
                kwargs = _baseline_kwargs()
                kwargs[field_name] = bad_value
                with self.assertRaises(VerifyError) as ctx:
                    WorktreeIdentityFacts(**kwargs)
                self.assertEqual(ctx.exception.reason, expected_reason)
                self.assertEqual(ctx.exception.reason, ctx.exception.reason.upper())

    def test_positional_arguments_raise_verify_error(self):
        for args in (("/tmp/worktrees/task-1",), ("a", "b")):
            with self.subTest(args=args):
                with self.assertRaises(VerifyError) as ctx:
                    WorktreeIdentityFacts(*args)
                self.assertEqual(ctx.exception.reason, "UNEXPECTED_POSITIONAL_ARGS")
                self.assertEqual(ctx.exception.reason, ctx.exception.reason.upper())

        with self.assertRaises(VerifyError) as ctx_with_kwargs:
            WorktreeIdentityFacts("extra", **_baseline_kwargs())
        self.assertEqual(ctx_with_kwargs.exception.reason, "UNEXPECTED_POSITIONAL_ARGS")
        self.assertEqual(ctx_with_kwargs.exception.reason, ctx_with_kwargs.exception.reason.upper())

    def test_unexpected_keyword_arguments_raise_verify_error(self):
        kwargs = _baseline_kwargs()
        kwargs["unexpected_fact"] = "value"
        with self.assertRaises(VerifyError) as ctx:
            WorktreeIdentityFacts(**kwargs)
        self.assertEqual(ctx.exception.reason, "UNEXPECTED_KEYWORD_ARGS")
        self.assertEqual(ctx.exception.reason, ctx.exception.reason.upper())
        self.assertIn("unexpected_fact", str(ctx.exception))

        with self.assertRaises(VerifyError) as ctx_only_bad:
            WorktreeIdentityFacts(unknown_key=123)
        self.assertEqual(ctx_only_bad.exception.reason, "UNEXPECTED_KEYWORD_ARGS")
        self.assertEqual(ctx_only_bad.exception.reason, ctx_only_bad.exception.reason.upper())


class VerifyWorktreeIdentityTests(unittest.TestCase):
    def test_identical_facts_are_verified_with_empty_mismatches(self):
        recorded = WorktreeIdentityFacts(**_baseline_kwargs())
        observed = WorktreeIdentityFacts(**_baseline_kwargs())
        result = verify_worktree_identity(recorded, observed)
        self.assertIsInstance(result, VerifyResult)
        self.assertTrue(result.verified)
        self.assertEqual(result.mismatches, ())

    def test_single_fact_mismatches(self):
        single_changes = [
            ("real_path", "/tmp/worktrees/task-2", "REAL_PATH_CHANGED"),
            ("device_id", 101, "DEVICE_CHANGED"),
            ("inode", 201, "INODE_CHANGED"),
            ("owner_uid", 502, "OWNER_CHANGED"),
            ("mode", 0o700, "MODE_CHANGED"),
            ("branch_name", "feat/other", "BRANCH_CHANGED"),
            ("head_commit", "fedcba9876543210fedcba9876543210fedcba98", "HEAD_MISMATCH"),
            ("lock_present", False, "LOCK_MISSING"),
            ("record_digest", "sha256:11111111111111111111111111111111", "RECORD_CHANGED"),
        ]
        recorded = WorktreeIdentityFacts(**_baseline_kwargs())
        for field_name, new_value, expected_reason in single_changes:
            with self.subTest(field=field_name):
                obs_kwargs = _baseline_kwargs()
                obs_kwargs[field_name] = new_value
                observed = WorktreeIdentityFacts(**obs_kwargs)
                result = verify_worktree_identity(recorded, observed)
                self.assertFalse(result.verified)
                self.assertEqual(len(result.mismatches), 1)
                mismatch = result.mismatches[0]
                self.assertIsInstance(mismatch, IdentityMismatch)
                self.assertEqual(mismatch.fact, field_name)
                self.assertEqual(mismatch.reason, expected_reason)
                self.assertEqual(mismatch.reason, mismatch.reason.upper())
                self.assertEqual(mismatch.recorded, getattr(recorded, field_name))
                self.assertEqual(mismatch.observed, new_value)

    def test_unexpected_lock_when_recorded_absent(self):
        rec_kwargs = _baseline_kwargs()
        rec_kwargs["lock_present"] = False
        obs_kwargs = _baseline_kwargs()
        obs_kwargs["lock_present"] = True
        result = verify_worktree_identity(
            WorktreeIdentityFacts(**rec_kwargs),
            WorktreeIdentityFacts(**obs_kwargs),
        )
        self.assertFalse(result.verified)
        self.assertEqual(len(result.mismatches), 1)
        self.assertEqual(result.mismatches[0].fact, "lock_present")
        self.assertEqual(result.mismatches[0].reason, "LOCK_UNEXPECTED")

    def test_several_mismatches_reported_together(self):
        recorded = WorktreeIdentityFacts(**_baseline_kwargs())
        obs_kwargs = _baseline_kwargs()
        obs_kwargs["real_path"] = "/tmp/worktrees/moved"
        obs_kwargs["inode"] = 999
        obs_kwargs["head_commit"] = "1111111111111111111111111111111111111111"
        obs_kwargs["lock_present"] = False
        observed = WorktreeIdentityFacts(**obs_kwargs)

        result = verify_worktree_identity(recorded, observed)
        self.assertFalse(result.verified)
        self.assertEqual(
            [(m.fact, m.reason) for m in result.mismatches],
            [
                ("real_path", "REAL_PATH_CHANGED"),
                ("inode", "INODE_CHANGED"),
                ("head_commit", "HEAD_MISMATCH"),
                ("lock_present", "LOCK_MISSING"),
            ],
        )

    def test_all_nine_mismatches_reported_together(self):
        recorded = WorktreeIdentityFacts(**_baseline_kwargs())
        observed = WorktreeIdentityFacts(
            real_path="/tmp/worktrees/other",
            device_id=999,
            inode=888,
            owner_uid=777,
            mode=0o700,
            branch_name="feat/different",
            head_commit="ffffffffffffffffffffffffffffffffffffffff",
            lock_present=False,
            record_digest="sha256:99999999999999999999999999999999",
        )
        result = verify_worktree_identity(recorded, observed)
        self.assertFalse(result.verified)
        self.assertEqual(len(result.mismatches), 9)
        self.assertEqual(
            [m.reason for m in result.mismatches],
            [
                "REAL_PATH_CHANGED",
                "DEVICE_CHANGED",
                "INODE_CHANGED",
                "OWNER_CHANGED",
                "MODE_CHANGED",
                "BRANCH_CHANGED",
                "HEAD_MISMATCH",
                "RECORD_CHANGED",
                "LOCK_MISSING",
            ],
        )

    def test_invalid_inputs_to_verify_raise_verify_error(self):
        valid = WorktreeIdentityFacts(**_baseline_kwargs())
        with self.assertRaises(VerifyError) as ctx_rec:
            verify_worktree_identity(None, valid)
        self.assertEqual(ctx_rec.exception.reason, "INVALID_RECORDED_FACTS")

        with self.assertRaises(VerifyError) as ctx_obs:
            verify_worktree_identity(valid, "not-facts")
        self.assertEqual(ctx_obs.exception.reason, "INVALID_OBSERVED_FACTS")


if __name__ == "__main__":
    unittest.main()
