"""#2793 tests for llmtool.project_check_store using a temporary HOME."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from llmtool import project_check_store as store
from llmtool.local_check_runner import (
    LOCAL_EXECUTION_MODE,
    STATUS_EXITED,
    STATUS_TIMEOUT,
    LocalCheckResult,
    StreamDigest,
)

PROJECT = "sample-project"
OTHER_PROJECT = "other-project"
TASK = "a" * 32
OTHER_TASK = "b" * 32
HEAD = "c" * 40
OTHER_HEAD = "d" * 40
TRUST = "e" * 64
OTHER_TRUST = "f" * 64
CHECKS = ["unit tests", "suite/lint"]
MALFORMED_MARKER = "synthetic-malformed-marker"
WRITE_FAILURE_MARKER = "synthetic-write-failure-marker"


def _digest(letter: str, seen: int, read: int) -> StreamDigest:
    return StreamDigest(
        sha256=letter * 64,
        bytes_seen=seen,
        bytes_read=read,
        bytes_truncated=seen - read,
    )


def _result(
    status: str = STATUS_EXITED,
    exit_code: int | None = 0,
) -> LocalCheckResult:
    return LocalCheckResult(
        status=status,
        exit_code=exit_code,
        duration_seconds=0.25,
        stdout=_digest("a", 12, 10),
        stderr=_digest("b", 5, 5),
        execution_mode=LOCAL_EXECUTION_MODE,
    )


class ProjectCheckStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(
            prefix="llmtool-project-check-home-"
        )
        self.addCleanup(self._tmpdir.cleanup)
        self.home = Path(self._tmpdir.name)
        env_patch = patch.dict(
            os.environ, {"HOME": str(self.home)}, clear=True
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _assert_refusal(
        self, expected_code, fn, *args, forbidden=(), **kwargs
    ):
        with self.assertRaises(store.ProjectCheckStoreError) as caught:
            fn(*args, **kwargs)
        exc = caught.exception
        self.assertEqual(exc.code, expected_code)
        self.assertEqual(str(exc), expected_code)
        self.assertEqual(exc.args, (expected_code,))
        for item in forbidden:
            self.assertNotIn(item, str(exc))
        return exc

    def _write_private_target(self, target: Path, payload: bytes) -> None:
        target.write_bytes(payload)
        target.chmod(0o600)

    def _assert_refusal_without_io(
        self, expected_code, fn, *args, **kwargs
    ):
        with patch.object(
            store.os, "open", side_effect=AssertionError("file touched")
        ), patch.object(
            store.os, "mkdir", side_effect=AssertionError("directory touched")
        ), patch.object(
            store.os, "listdir", side_effect=AssertionError("directory read")
        ), patch.object(
            store.os, "lstat", side_effect=AssertionError("entry inspected")
        ), patch(
            "builtins.open", side_effect=AssertionError("file touched")
        ):
            self._assert_refusal(expected_code, fn, *args, **kwargs)

    def _complete_record(
        self,
        project=PROJECT,
        task=TASK,
        head=HEAD,
        trust=TRUST,
        checks=CHECKS,
    ) -> Path:
        claim = store.claim_project_check_record(
            project, task, head, trust, checks
        )
        self.assertEqual(claim.action, store.CLAIM_RUN)
        for check in checks:
            store.save_project_check_result(
                project, task, head, trust, check, _result()
            )
        store.save_project_check_decision(
            project, task, head, trust, store.DECISION_PASSED
        )
        return store.project_check_record_path(project, task, head, trust)

    def test_claim_saves_in_order_and_reentry_returns_stored_decision(self):
        claim = store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        self.assertEqual(claim.action, store.CLAIM_RUN)
        self.assertIsNone(claim.decision)

        target = store.project_check_record_path(
            PROJECT, TASK, HEAD, TRUST
        )
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        directory = target.parent
        while directory != self.home:
            self.assertEqual(
                stat.S_IMODE(directory.stat().st_mode), 0o700, directory
            )
            directory = directory.parent

        first = store.save_project_check_result(
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], _result()
        )
        self.assertEqual(
            [entry.check for entry in first.entries], [CHECKS[0]]
        )
        self.assertEqual(first.entries[0].outcome, store.OUTCOME_PASS)
        self.assertIsNone(first.entries[0].refusal)

        second = store.save_project_check_result(
            PROJECT, TASK, HEAD, TRUST, CHECKS[1], _result()
        )
        self.assertEqual(
            [entry.check for entry in second.entries], CHECKS
        )
        self.assertEqual(
            [entry.outcome for entry in second.entries],
            [store.OUTCOME_PASS, store.OUTCOME_PASS],
        )

        completed = store.save_project_check_decision(
            PROJECT, TASK, HEAD, TRUST, store.DECISION_PASSED
        )
        self.assertTrue(completed.complete)
        self.assertEqual(completed.decision, store.DECISION_PASSED)

        loaded = store.load_project_check_record(PROJECT, TASK, HEAD, TRUST)
        self.assertEqual(loaded, completed)
        raw_before = target.read_bytes()

        again = store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        self.assertEqual(again.action, store.CLAIM_REUSE)
        self.assertEqual(again.decision, store.DECISION_PASSED)
        self.assertEqual(target.read_bytes(), raw_before)

    def test_changed_commit_or_trust_digest_needs_a_fresh_record(self):
        self._complete_record()

        self.assertIsNone(
            store.load_project_check_record(
                PROJECT, TASK, OTHER_HEAD, TRUST
            )
        )
        other_head = store.claim_project_check_record(
            PROJECT, TASK, OTHER_HEAD, TRUST, CHECKS
        )
        self.assertEqual(other_head.action, store.CLAIM_RUN)
        self.assertIsNone(other_head.decision)

        self.assertIsNone(
            store.load_project_check_record(
                PROJECT, TASK, HEAD, OTHER_TRUST
            )
        )
        other_trust = store.claim_project_check_record(
            PROJECT, TASK, HEAD, OTHER_TRUST, CHECKS
        )
        self.assertEqual(other_trust.action, store.CLAIM_RUN)
        self.assertIsNone(other_trust.decision)

        self.assertIsNone(
            store.load_project_check_record(
                PROJECT, OTHER_TASK, HEAD, TRUST
            )
        )
        self.assertIsNone(
            store.load_project_check_record(
                OTHER_PROJECT, TASK, HEAD, TRUST
            )
        )
        still_stored = store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        self.assertEqual(still_stored.action, store.CLAIM_REUSE)
        self.assertEqual(still_stored.decision, store.DECISION_PASSED)

    def test_partial_or_interrupted_record_blocks_a_rerun(self):
        first_claim = store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        self.assertEqual(first_claim.action, store.CLAIM_RUN)

        blocked = store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        self.assertEqual(blocked.action, store.CLAIM_BLOCK)
        self.assertIsNone(blocked.decision)

        partial = store.save_project_check_result(
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], _result()
        )
        self.assertIsNone(partial.decision)
        blocked_again = store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        self.assertEqual(blocked_again.action, store.CLAIM_BLOCK)
        self.assertIsNone(blocked_again.decision)

        store.claim_project_check_record(
            PROJECT, TASK, OTHER_HEAD, TRUST, CHECKS
        )
        store.save_project_check_result(
            PROJECT, TASK, OTHER_HEAD, TRUST, CHECKS[0],
            _result(STATUS_TIMEOUT, None),
        )
        timed_out = store.load_project_check_record(
            PROJECT, TASK, OTHER_HEAD, TRUST
        )
        self.assertEqual(timed_out.entries[0].outcome, store.OUTCOME_NOT_FINISHED)
        self.assertIsNone(timed_out.decision)
        self.assertEqual(
            store.claim_project_check_record(
                PROJECT, TASK, OTHER_HEAD, TRUST, CHECKS
            ).action,
            store.CLAIM_BLOCK,
        )
        store.save_project_check_decision(
            PROJECT, TASK, OTHER_HEAD, TRUST,
            store.DECISION_NOT_FINISHED,
        )
        reused = store.claim_project_check_record(
            PROJECT, TASK, OTHER_HEAD, TRUST, CHECKS
        )
        self.assertEqual(reused.action, store.CLAIM_REUSE)
        self.assertEqual(reused.decision, store.DECISION_NOT_FINISHED)

    def test_failure_and_refusal_decisions_round_trip(self):
        store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        store.save_project_check_result(
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], _result()
        )
        store.save_project_check_result(
            PROJECT, TASK, HEAD, TRUST, CHECKS[1],
            _result(STATUS_EXITED, 7),
        )
        failed = store.save_project_check_decision(
            PROJECT, TASK, HEAD, TRUST, store.DECISION_FAILED
        )
        self.assertEqual(
            [entry.outcome for entry in failed.entries],
            [store.OUTCOME_PASS, store.OUTCOME_FAIL],
        )
        self.assertEqual(failed.decision, store.DECISION_FAILED)
        self.assertEqual(
            store.claim_project_check_record(
                PROJECT, TASK, HEAD, TRUST, CHECKS
            ).decision,
            store.DECISION_FAILED,
        )

        store.claim_project_check_record(
            PROJECT, OTHER_TASK, HEAD, TRUST, CHECKS
        )
        refused = store.save_project_check_refusal(
            PROJECT, OTHER_TASK, HEAD, TRUST, CHECKS[0],
            "PROJECT_DECLARED_CHECKS_REFUSED",
        )
        self.assertEqual(refused.entries[0].outcome, store.OUTCOME_REFUSED)
        self.assertEqual(
            refused.entries[0].refusal, "PROJECT_DECLARED_CHECKS_REFUSED"
        )
        store.save_project_check_decision(
            PROJECT, OTHER_TASK, HEAD, TRUST, store.DECISION_REFUSED
        )
        retry = store.claim_project_check_record(
            PROJECT, OTHER_TASK, HEAD, TRUST, CHECKS
        )
        self.assertEqual(retry.action, store.CLAIM_RUN)
        self.assertIsNone(retry.decision)
        cleared = store.load_project_check_record(
            PROJECT, OTHER_TASK, HEAD, TRUST
        )
        self.assertEqual(cleared.entries, ())
        self.assertIsNone(cleared.decision)

        store.claim_project_check_record(
            PROJECT, TASK, OTHER_HEAD, TRUST, CHECKS
        )
        store.save_project_check_decision(
            PROJECT, TASK, OTHER_HEAD, TRUST, store.DECISION_REFUSED
        )
        retry = store.claim_project_check_record(
            PROJECT, TASK, OTHER_HEAD, TRUST, CHECKS
        )
        self.assertEqual(retry.action, store.CLAIM_RUN)
        self.assertIsNone(retry.decision)

    def test_refusal_retry_clears_earlier_passes_and_stores_both_again(self):
        store.claim_project_check_record(PROJECT, TASK, HEAD, TRUST, CHECKS)
        store.save_project_check_result(
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], _result()
        )
        store.save_project_check_refusal(
            PROJECT, TASK, HEAD, TRUST, CHECKS[1],
            "PROJECT_DECLARED_CHECKS_REFUSED",
        )
        store.save_project_check_decision(
            PROJECT, TASK, HEAD, TRUST, store.DECISION_REFUSED
        )

        retry = store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        self.assertEqual(retry.action, store.CLAIM_RUN)
        self.assertIsNone(retry.decision)
        cleared = store.load_project_check_record(PROJECT, TASK, HEAD, TRUST)
        self.assertIsNone(cleared.decision)
        self.assertEqual(cleared.entries, ())

        for check in CHECKS:
            stored = store.save_project_check_result(
                PROJECT, TASK, HEAD, TRUST, check, _result()
            )
        self.assertEqual([entry.check for entry in stored.entries], CHECKS)
        self.assertEqual(
            [entry.outcome for entry in stored.entries],
            [store.OUTCOME_PASS, store.OUTCOME_PASS],
        )
        store.save_project_check_decision(
            PROJECT, TASK, HEAD, TRUST, store.DECISION_PASSED
        )
        reused = store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        self.assertEqual(reused.action, store.CLAIM_REUSE)
        self.assertEqual(reused.decision, store.DECISION_PASSED)

    def test_order_and_completion_are_enforced(self):
        store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        self._assert_refusal(
            store.PROJECT_CHECK_ORDER_INVALID,
            store.save_project_check_result,
            PROJECT, TASK, HEAD, TRUST, CHECKS[1], _result(),
        )
        store.save_project_check_result(
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], _result()
        )
        self._assert_refusal(
            store.PROJECT_CHECK_ORDER_INVALID,
            store.save_project_check_result,
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], _result(),
        )
        self._assert_refusal(
            store.PROJECT_CHECK_DECISION_INVALID,
            store.save_project_check_decision,
            PROJECT, TASK, HEAD, TRUST, store.DECISION_PASSED,
        )
        self._assert_refusal(
            store.PROJECT_CHECK_DECISION_INVALID,
            store.save_project_check_decision,
            PROJECT, TASK, HEAD, TRUST, store.DECISION_FAILED,
        )
        store.save_project_check_result(
            PROJECT, TASK, HEAD, TRUST, CHECKS[1],
            _result(STATUS_EXITED, 3),
        )
        self._assert_refusal(
            store.PROJECT_CHECK_DECISION_INVALID,
            store.save_project_check_decision,
            PROJECT, TASK, HEAD, TRUST, store.DECISION_PASSED,
        )
        store.save_project_check_decision(
            PROJECT, TASK, HEAD, TRUST, store.DECISION_FAILED
        )
        self._assert_refusal(
            store.PROJECT_CHECK_COMPLETE,
            store.save_project_check_result,
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], _result(),
        )
        self._assert_refusal(
            store.PROJECT_CHECK_COMPLETE,
            store.save_project_check_decision,
            PROJECT, TASK, HEAD, TRUST, store.DECISION_FAILED,
        )

        self._assert_refusal(
            store.PROJECT_CHECK_NOT_CLAIMED,
            store.save_project_check_decision,
            PROJECT, TASK, OTHER_HEAD, TRUST, store.DECISION_PASSED,
        )
        store.claim_project_check_record(
            PROJECT, OTHER_TASK, HEAD, TRUST, CHECKS
        )
        store.save_project_check_result(
            PROJECT, OTHER_TASK, HEAD, TRUST, CHECKS[0],
            _result(STATUS_EXITED, 1),
        )
        self._assert_refusal(
            store.PROJECT_CHECK_ORDER_INVALID,
            store.save_project_check_result,
            PROJECT, OTHER_TASK, HEAD, TRUST, CHECKS[1], _result(),
        )
        store.save_project_check_decision(
            PROJECT, OTHER_TASK, HEAD, TRUST, store.DECISION_FAILED
        )

    def test_corrupt_mismatched_and_oversized_records_are_refused(self):
        target = self._complete_record()
        complete_payload = json.loads(target.read_text(encoding="utf-8"))

        for field, value in (
            ("project", OTHER_PROJECT),
            ("task", OTHER_TASK),
            ("head", OTHER_HEAD),
            ("trust_digest", OTHER_TRUST),
        ):
            with self.subTest(mismatch=field):
                changed = dict(complete_payload)
                changed[field] = value
                self._write_private_target(
                    target, json.dumps(changed).encode("utf-8")
                )
                self._assert_refusal(
                    store.PROJECT_CHECK_MISMATCHED,
                    store.load_project_check_record,
                    PROJECT, TASK, HEAD, TRUST,
                    forbidden=(
                        PROJECT, TASK, HEAD, TRUST, OTHER_PROJECT,
                        OTHER_TASK, OTHER_HEAD, OTHER_TRUST,
                        str(self.home),
                    ),
                )

        def changed_payload(**changes):
            value = json.loads(json.dumps(complete_payload))
            for key, replacement in changes.items():
                if replacement is _MISSING:
                    value.pop(key)
                else:
                    value[key] = replacement
            return json.dumps(value).encode("utf-8")

        def changed_entry(**changes):
            entries = [dict(entry) for entry in complete_payload["entries"]]
            for key, replacement in changes.items():
                if replacement is _MISSING:
                    entries[0].pop(key)
                else:
                    entries[0][key] = replacement
            return changed_payload(entries=entries)

        duplicate_schema = target.read_bytes().replace(
            b'"schema": 1',
            b'"schema": 1, "schema": 1',
            1,
        )
        malformed = (
            b"{not-json",
            MALFORMED_MARKER.encode("utf-8"),
            b"[]",
            duplicate_schema,
            changed_payload(schema=_MISSING),
            changed_payload(extra=1),
            changed_payload(schema=True),
            changed_payload(schema=2),
            changed_payload(checks=[]),
            changed_payload(checks=["unit tests", "unit tests"]),
            changed_payload(checks=["bad\nname", "suite/lint"]),
            changed_payload(checks="unit tests"),
            changed_payload(entries="not-a-list"),
            changed_payload(entries=[{"check": CHECKS[0]}]),
            changed_entry(outcome="PENDING"),
            changed_entry(outcome=store.OUTCOME_REFUSED, refusal=None),
            changed_entry(
                outcome=store.OUTCOME_REFUSED,
                refusal=MALFORMED_MARKER,
            ),
            changed_entry(
                outcome=store.OUTCOME_PASS,
                refusal="LOCAL_CHECK_SPAWN_FAILED",
            ),
            changed_payload(decision="UNKNOWN"),
            changed_payload(decision=store.DECISION_PASSED, entries=[]),
            changed_payload(decision=store.DECISION_FAILED),
            changed_payload(decision=store.DECISION_REFUSED),
            changed_payload(entries=list(reversed(
                complete_payload["entries"]
            ))),
        )
        for raw in malformed:
            with self.subTest(payload=raw[:48]):
                self._write_private_target(target, raw)
                self._assert_refusal(
                    store.PROJECT_CHECK_MALFORMED,
                    store.load_project_check_record,
                    PROJECT, TASK, HEAD, TRUST,
                    forbidden=(
                        PROJECT, TASK, HEAD, TRUST, MALFORMED_MARKER,
                        str(self.home),
                    ),
                )

        self._write_private_target(
            target, b"x" * (store.MAX_RECORD_BYTES + 1)
        )
        self._assert_refusal(
            store.PROJECT_CHECK_OVERSIZED,
            store.load_project_check_record,
            PROJECT, TASK, HEAD, TRUST,
            forbidden=(PROJECT, TASK, HEAD, TRUST, str(self.home)),
        )

    def test_unsafe_symlink_and_unreadable_records_are_refused(self):
        target = self._complete_record()
        original = target.read_bytes()

        target.chmod(0o644)
        self._assert_refusal(
            store.PROJECT_CHECK_FILE_UNSAFE,
            store.load_project_check_record,
            PROJECT, TASK, HEAD, TRUST,
            forbidden=(PROJECT, TASK, HEAD, TRUST, str(target)),
        )
        target.chmod(0o600)

        trust_dir = target.parent
        trust_dir.chmod(0o777)
        try:
            self._assert_refusal(
                store.PROJECT_CHECK_DIRECTORY_UNSAFE,
                store.load_project_check_record,
                PROJECT, TASK, HEAD, TRUST,
                forbidden=(PROJECT, TASK, HEAD, TRUST, str(trust_dir)),
            )
        finally:
            trust_dir.chmod(0o700)

        decoy = self.home / "decoy-record.json"
        decoy.write_bytes(original)
        decoy.chmod(0o600)
        target.unlink()
        target.symlink_to(decoy)
        self._assert_refusal(
            store.PROJECT_CHECK_SYMLINK,
            store.load_project_check_record,
            PROJECT, TASK, HEAD, TRUST,
            forbidden=(PROJECT, TASK, HEAD, TRUST, str(target)),
        )
        target.unlink()
        target.write_bytes(original)
        target.chmod(0o600)

        real_open = os.open

        def fail_target(path, flags, *args, **kwargs):
            if Path(path) == target:
                raise PermissionError
            return real_open(path, flags, *args, **kwargs)

        with patch.object(
            store.os, "open", side_effect=fail_target
        ):
            self._assert_refusal(
                store.PROJECT_CHECK_UNREADABLE,
                store.load_project_check_record,
                PROJECT, TASK, HEAD, TRUST,
                forbidden=(PROJECT, TASK, HEAD, TRUST, str(target)),
            )

        target.unlink()
        trust_dir.rmdir()
        real_dir = self.home / "real-record-dir"
        real_dir.mkdir(mode=0o700)
        moved = real_dir / store.PROJECT_CHECK_RECORD_FILENAME
        moved.write_bytes(original)
        moved.chmod(0o600)
        trust_dir.symlink_to(real_dir)
        self._assert_refusal(
            store.PROJECT_CHECK_SYMLINK,
            store.load_project_check_record,
            PROJECT, TASK, HEAD, TRUST,
            forbidden=(PROJECT, TASK, HEAD, TRUST, str(trust_dir)),
        )

    def test_record_stores_no_commands_output_paths_or_exception_text(self):
        store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        target = store.project_check_record_path(
            PROJECT, TASK, HEAD, TRUST
        )
        store.save_project_check_result(
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], _result()
        )
        store.save_project_check_refusal(
            PROJECT, TASK, HEAD, TRUST, CHECKS[1],
            "LOCAL_CHECK_SPAWN_FAILED",
        )
        store.save_project_check_decision(
            PROJECT, TASK, HEAD, TRUST, store.DECISION_REFUSED
        )
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(
            set(payload),
            {
                "schema", "project", "task", "head", "trust_digest",
                "checks", "entries", "decision",
            },
        )
        self.assertEqual(
            payload["entries"],
            [
                {
                    "check": CHECKS[0],
                    "outcome": store.OUTCOME_PASS,
                    "refusal": None,
                },
                {
                    "check": CHECKS[1],
                    "outcome": store.OUTCOME_REFUSED,
                    "refusal": "LOCAL_CHECK_SPAWN_FAILED",
                },
            ],
        )
        raw_text = target.read_text(encoding="utf-8")
        self.assertNotIn(str(self.home), raw_text)
        self.assertNotIn(str(target), raw_text)
        self.assertNotIn(str(target.parent), raw_text)
        for forbidden in (
            "synthetic-command-marker",
            "synthetic-output-marker",
            "synthetic-exception-marker",
        ):
            self.assertNotIn(forbidden, raw_text)

        invalid_refusal = "synthetic exception text /tmp/marker-path"
        self._assert_refusal(
            store.PROJECT_CHECK_REFUSAL_INVALID,
            store.save_project_check_refusal,
            PROJECT, TASK, OTHER_HEAD, TRUST, CHECKS[0],
            invalid_refusal,
            forbidden=(invalid_refusal, "synthetic", "marker-path"),
        )

        self._write_private_target(
            target,
            json.dumps({
                "exception": "synthetic-exception-marker",
                "path": str(self.home),
            }).encode("utf-8"),
        )
        self._assert_refusal(
            store.PROJECT_CHECK_MALFORMED,
            store.load_project_check_record,
            PROJECT, TASK, HEAD, TRUST,
            forbidden=(
                "synthetic-exception-marker", str(self.home),
                PROJECT, TASK, HEAD, TRUST,
            ),
        )

    def test_invalid_inputs_are_refused_before_any_file_is_touched(self):
        for bad_project in ("Bad_Project", "../bad", "", None):
            with self.subTest(project=bad_project):
                self._assert_refusal_without_io(
                    store.PROJECT_CHECK_PROJECT_INVALID,
                    store.claim_project_check_record,
                    bad_project, TASK, HEAD, TRUST, CHECKS,
                )
                self._assert_refusal_without_io(
                    store.PROJECT_CHECK_PROJECT_INVALID,
                    store.load_project_check_record,
                    bad_project, TASK, HEAD, TRUST,
                )

        for bad_task in ("bad/task", "..", "", "a" * 129, "task name", None, 7):
            with self.subTest(task=bad_task):
                self._assert_refusal_without_io(
                    store.PROJECT_CHECK_TASK_INVALID,
                    store.claim_project_check_record,
                    PROJECT, bad_task, HEAD, TRUST, CHECKS,
                )
                self._assert_refusal_without_io(
                    store.PROJECT_CHECK_TASK_INVALID,
                    store.load_project_check_record,
                    PROJECT, bad_task, HEAD, TRUST,
                )

        for bad_head in ("c" * 39, "C" * 40, "g" * 40, "c" * 40 + "\n", None):
            with self.subTest(head=bad_head):
                self._assert_refusal_without_io(
                    store.PROJECT_CHECK_HEAD_INVALID,
                    store.claim_project_check_record,
                    PROJECT, TASK, bad_head, TRUST, CHECKS,
                )

        for bad_trust in (
            "e" * 63, "E" * 64, "g" * 64, "e" * 64 + "\n", None,
        ):
            with self.subTest(trust=bad_trust):
                self._assert_refusal_without_io(
                    store.PROJECT_CHECK_TRUST_INVALID,
                    store.claim_project_check_record,
                    PROJECT, TASK, HEAD, bad_trust, CHECKS,
                )

        for bad_names in ([], "unit tests", ["bad\nname", CHECKS[1]],
                          [CHECKS[0], CHECKS[0]]):
            expected = (
                store.PROJECT_CHECK_NAME_INVALID
                if bad_names == ["bad\nname", CHECKS[1]]
                else store.PROJECT_CHECK_NAMES_INVALID
            )
            with self.subTest(check_names=bad_names):
                self._assert_refusal_without_io(
                    expected,
                    store.claim_project_check_record,
                    PROJECT, TASK, HEAD, TRUST, bad_names,
                )

        for bad_result in (
            _result("PENDING", 0),
            _result(STATUS_EXITED, None),
            _result(STATUS_TIMEOUT, 0),
            LocalCheckResult(
                status=STATUS_EXITED,
                exit_code=0,
                duration_seconds=0.25,
                stdout=_digest("a", 1, 1),
                stderr=_digest("b", 1, 1),
                execution_mode="remote",
            ),
            None,
        ):
            with self.subTest(result=bad_result):
                self._assert_refusal_without_io(
                    store.PROJECT_CHECK_OUTCOME_INVALID,
                    store.save_project_check_result,
                    PROJECT, TASK, HEAD, TRUST, CHECKS[0], bad_result,
                )

        self._assert_refusal_without_io(
            store.PROJECT_CHECK_REFUSAL_INVALID,
            store.save_project_check_refusal,
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], "lowercase refusal",
        )
        self._assert_refusal_without_io(
            store.PROJECT_CHECK_OUTCOME_INVALID,
            store.save_project_check_outcome,
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], "PASSED",
        )
        self._assert_refusal_without_io(
            store.PROJECT_CHECK_OUTCOME_INVALID,
            store.save_project_check_outcome,
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], store.OUTCOME_PASS,
            refusal="LOCAL_CHECK_SPAWN_FAILED",
        )
        self._assert_refusal_without_io(
            store.PROJECT_CHECK_DECISION_INVALID,
            store.save_project_check_decision,
            PROJECT, TASK, HEAD, TRUST, "UNKNOWN",
        )
        self.assertFalse((self.home / ".config").exists())

    def test_record_update_is_atomic_and_leaves_old_record_on_failure(self):
        store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, CHECKS
        )
        store.save_project_check_result(
            PROJECT, TASK, HEAD, TRUST, CHECKS[0], _result()
        )
        target = store.project_check_record_path(
            PROJECT, TASK, HEAD, TRUST
        )
        before = target.read_bytes()

        with patch.object(
            store.os,
            "replace",
            side_effect=OSError(WRITE_FAILURE_MARKER),
        ):
            self._assert_refusal(
                store.PROJECT_CHECK_WRITE_FAILED,
                store.save_project_check_result,
                PROJECT, TASK, HEAD, TRUST, CHECKS[1], _result(),
                forbidden=(WRITE_FAILURE_MARKER, str(target)),
            )
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(
            sorted(path.name for path in target.parent.iterdir()),
            [store.PROJECT_CHECK_RECORD_FILENAME],
        )


_MISSING = object()


if __name__ == "__main__":
    unittest.main()
