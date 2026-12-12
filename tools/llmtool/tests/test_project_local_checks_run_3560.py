"""#3560 A13.2 tests for llmtool.project_local_checks_run.

The local run and the result save are replaced by recording stand-ins, so no
process starts and no user file is written.  The one read-back test uses a
temporary HOME and the real store; its inputs are synthetic.
"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import local_check_result_store as store
from llmtool import project_local_checks_run as runner
from llmtool.local_check_runner import (
    LOCAL_EXECUTION_MODE,
    MAX_OUTPUT_BYTES,
    MAX_TIMEOUT_SECONDS,
    STATUS_EXITED,
    STATUS_TIMEOUT,
    LocalCheckResult,
    StreamDigest,
)
from llmtool.project_checks import ProjectCheck
from llmtool.selfdev_local_check import (
    BACKEND_LOCAL,
    SELFDEV_LOCAL_TREE_DIRTY,
    SelfdevLocalCheckError,
    SelfdevLocalCheckResult,
)

PROJECT = "sample-project"
HEAD = "0123456789abcdef" * 2 + "01234567"
REPOSITORY = "/synthetic/repository/path"
PASSING_CHECK = "unit tests"
FAILING_CHECK = "lint"
THIRD_CHECK = "types"
SYNTHETIC_COMMAND = "synthetic-command-marker"
SYNTHETIC_EXCEPTION = "synthetic-run-value-marker"
SYNTHETIC_OUTCOME_EXCEPTION = "synthetic-outcome-value-marker"
SAVE_FAILURE_PATH = "/synthetic/exported/path"
SAVE_FAILURE_COMMAND = "synthetic-save-command-marker"
SAVE_FAILURE_OUTPUT = "synthetic save output marker"


def _digest(letter: str) -> StreamDigest:
    return StreamDigest(
        sha256=letter * 64, bytes_seen=0, bytes_read=0, bytes_truncated=0
    )


def _result(
    status: str = STATUS_EXITED, exit_code: int | None = 0
) -> LocalCheckResult:
    return LocalCheckResult(
        status=status,
        exit_code=exit_code,
        duration_seconds=0.0,
        stdout=_digest("a"),
        stderr=_digest("b"),
        execution_mode=LOCAL_EXECUTION_MODE,
    )


def _run_result(result: LocalCheckResult) -> SelfdevLocalCheckResult:
    return SelfdevLocalCheckResult(
        backend=BACKEND_LOCAL, commit=HEAD, outcome=result
    )


def _local(name: str, command: str = SYNTHETIC_COMMAND) -> ProjectCheck:
    return ProjectCheck(name=name, mode="local", command=(command,))


class _RunRecorder:
    """A local-run stand-in that records calls and replays fixed outcomes."""

    def __init__(self, outcomes):
        self.calls = []
        self._outcomes = list(outcomes)

    def __call__(
        self, repository, commit, argv, *, timeout_seconds, max_output_bytes
    ):
        self.calls.append(
            (repository, commit, argv, timeout_seconds, max_output_bytes)
        )
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return _run_result(outcome)


class _SaveRecorder:
    def __init__(self):
        self.calls = []

    def __call__(self, project, head, check_name, result):
        self.calls.append((project, head, check_name, result))
        return Path("/synthetic/ignored")


class _SaveRecorderFailingSecond:
    """A save stand-in whose second call raises the given exception."""

    def __init__(self, error):
        self.calls = []
        self._error = error

    def __call__(self, project, head, check_name, result):
        self.calls.append((project, head, check_name, result))
        if len(self.calls) == 2:
            raise self._error
        return Path("/synthetic/ignored")


class ProjectLocalChecksRunTests(unittest.TestCase):
    def test_two_local_checks_run_and_save_in_order_and_read_back(self):
        with tempfile.TemporaryDirectory(
            prefix="llmtool-local-checks-home-"
        ) as home, patch.dict(
            os.environ, {"HOME": home}, clear=True
        ):
            passing = _result()
            failing = _result(STATUS_EXITED, 1)
            run = _RunRecorder((passing, failing))

            outcomes = runner.run_project_local_checks(
                PROJECT,
                (_local(PASSING_CHECK), _local(FAILING_CHECK)),
                REPOSITORY,
                HEAD,
                run=run,
            )

            self.assertEqual(
                [call[2] for call in run.calls],
                [[SYNTHETIC_COMMAND], [SYNTHETIC_COMMAND]],
            )
            for call in run.calls:
                self.assertEqual(call[3], MAX_TIMEOUT_SECONDS)
                self.assertEqual(call[4], MAX_OUTPUT_BYTES)
            self.assertEqual(
                [outcome.name for outcome in outcomes],
                [PASSING_CHECK, FAILING_CHECK],
            )
            self.assertEqual(
                [outcome.result for outcome in outcomes],
                [passing, failing],
            )
            self.assertEqual(
                store.load_local_check_result(PROJECT, HEAD, PASSING_CHECK),
                passing,
            )
            self.assertEqual(
                store.load_local_check_result(PROJECT, HEAD, FAILING_CHECK),
                failing,
            )

    def test_a_timeout_is_saved_and_the_next_check_still_runs(self):
        timed_out = _result(STATUS_TIMEOUT, None)
        passing = _result()
        run = _RunRecorder((timed_out, passing))
        save = _SaveRecorder()

        outcomes = runner.run_project_local_checks(
            PROJECT,
            (_local(PASSING_CHECK), _local(FAILING_CHECK)),
            REPOSITORY,
            HEAD,
            run=run,
            save=save,
        )

        self.assertEqual(
            [call[2] for call in save.calls],
            [PASSING_CHECK, FAILING_CHECK],
        )
        self.assertEqual(
            [call[3] for call in save.calls], [timed_out, passing]
        )
        self.assertTrue(outcomes[0].result.timed_out)

    def test_a_refusal_saves_nothing_more_and_reports_the_run_code(self):
        first = _result()
        run = _RunRecorder(
            (
                first,
                SelfdevLocalCheckError(SELFDEV_LOCAL_TREE_DIRTY),
                _result(),
            )
        )
        save = _SaveRecorder()

        outcomes = runner.run_project_local_checks(
            PROJECT,
            (
                _local(PASSING_CHECK, "first-synthetic-command"),
                _local(FAILING_CHECK, "second-synthetic-command"),
                _local(THIRD_CHECK, "third-synthetic-command"),
            ),
            REPOSITORY,
            HEAD,
            run=run,
            save=save,
        )

        self.assertEqual(
            [call[2] for call in run.calls],
            [
                ["first-synthetic-command"],
                ["second-synthetic-command"],
            ],
        )
        self.assertEqual([call[2] for call in save.calls], [PASSING_CHECK])
        self.assertEqual(
            [outcome.name for outcome in outcomes],
            [PASSING_CHECK, FAILING_CHECK],
        )
        self.assertEqual(outcomes[0].result, first)
        self.assertIsNone(outcomes[1].result)
        self.assertEqual(
            outcomes[1].refusal_code, SELFDEV_LOCAL_TREE_DIRTY
        )

    def test_a_save_failure_is_sanitized_and_stops_the_remaining_checks(self):
        first = _result()
        save_error = RuntimeError(
            " ".join(
                (SAVE_FAILURE_PATH, SAVE_FAILURE_COMMAND, SAVE_FAILURE_OUTPUT)
            )
        )
        run = _RunRecorder((first, _result(), _result()))
        save = _SaveRecorderFailingSecond(save_error)

        with self.assertRaises(runner.ProjectLocalChecksError) as raised:
            runner.run_project_local_checks(
                PROJECT,
                (
                    _local(PASSING_CHECK, "first-synthetic-command"),
                    _local(FAILING_CHECK, "second-synthetic-command"),
                    _local(THIRD_CHECK, "third-synthetic-command"),
                ),
                REPOSITORY,
                HEAD,
                run=run,
                save=save,
            )

        error = raised.exception
        self.assertEqual(
            error.code, runner.PROJECT_LOCAL_CHECKS_SAVE_FAILED
        )
        self.assertEqual(
            str(error), runner.PROJECT_LOCAL_CHECKS_SAVE_FAILED
        )
        # The first result was saved before the failure and the later check
        # was never run.
        self.assertEqual(
            [call[2] for call in save.calls],
            [PASSING_CHECK, FAILING_CHECK],
        )
        self.assertEqual(len(run.calls), 2)
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        self.assertNotIn(save_error, error.args)
        for text in (
            SAVE_FAILURE_PATH,
            SAVE_FAILURE_COMMAND,
            SAVE_FAILURE_OUTPUT,
        ):
            self.assertNotIn(text, str(error))
            self.assertNotIn(text, repr(error))
            self.assertNotIn(text, repr(error.args))

    def test_other_modes_are_neither_run_nor_saved_nor_reported(self):
        remote = ProjectCheck(
            name="remote check", mode="remote", command=("true",)
        )
        github = ProjectCheck(
            name="github check",
            mode="github",
            github_check="synthetic-workflow-check",
        )
        run = _RunRecorder(())
        save = _SaveRecorder()

        for checks in ((), (remote, github), (remote,)):
            with self.subTest(count=len(checks)):
                self.assertEqual(
                    runner.run_project_local_checks(
                        PROJECT,
                        checks,
                        REPOSITORY,
                        HEAD,
                        run=run,
                        save=save,
                    ),
                    (),
                )

        self.assertEqual(run.calls, [])
        self.assertEqual(save.calls, [])

    def test_invalid_inputs_are_refused_before_anything_runs(self):
        run = _RunRecorder(())
        save = _SaveRecorder()
        valid_checks = (_local(PASSING_CHECK),)
        cases = (
            ("project", "Bad_Project", valid_checks, REPOSITORY, HEAD),
            ("project empty", "", valid_checks, REPOSITORY, HEAD),
            (
                "head short",
                PROJECT,
                valid_checks,
                REPOSITORY,
                HEAD[:39],
            ),
            (
                "head upper",
                PROJECT,
                valid_checks,
                REPOSITORY,
                HEAD.upper(),
            ),
            (
                "head newline",
                PROJECT,
                valid_checks,
                REPOSITORY,
                HEAD + "\n",
            ),
            (
                "checks not a sequence",
                PROJECT,
                {"name": PASSING_CHECK},
                REPOSITORY,
                HEAD,
            ),
            (
                "check not validated",
                PROJECT,
                ({"name": PASSING_CHECK},),
                REPOSITORY,
                HEAD,
            ),
            (
                "local check without command",
                PROJECT,
                (ProjectCheck(name=PASSING_CHECK, mode="local"),),
                REPOSITORY,
                HEAD,
            ),
            (
                "duplicate check names",
                PROJECT,
                (_local(PASSING_CHECK), _local(PASSING_CHECK)),
                REPOSITORY,
                HEAD,
            ),
        )

        for label, project, checks, repository, head in cases:
            with self.subTest(case=label):
                with self.assertRaises(runner.ProjectLocalChecksError) as raised:
                    runner.run_project_local_checks(
                        project,
                        checks,
                        repository,
                        head,
                        run=run,
                        save=save,
                    )
                self.assertEqual(
                    raised.exception.code, runner.PROJECT_LOCAL_CHECKS_INVALID
                )
                self.assertEqual(
                    str(raised.exception),
                    runner.PROJECT_LOCAL_CHECKS_INVALID,
                )

        self.assertEqual(run.calls, [])
        self.assertEqual(save.calls, [])

    def test_no_caller_value_leaks_from_a_return_or_a_refusal(self):
        save = _SaveRecorder()
        outcomes = runner.run_project_local_checks(
            PROJECT,
            (_local(PASSING_CHECK),),
            REPOSITORY,
            HEAD,
            run=_RunRecorder((_result(),)),
            save=save,
        )
        rendered = repr(outcomes)
        for value in (REPOSITORY, SYNTHETIC_COMMAND, str(HEAD)):
            self.assertNotIn(value, rendered)

        def explode(*_args, **_kwargs):
            raise RuntimeError(SYNTHETIC_EXCEPTION)

        with self.assertRaises(runner.ProjectLocalChecksError) as raised:
            runner.run_project_local_checks(
                PROJECT,
                (_local(PASSING_CHECK),),
                REPOSITORY,
                HEAD,
                run=explode,
                save=save,
            )
        error = raised.exception
        self.assertEqual(error.code, runner.PROJECT_LOCAL_CHECKS_RUN_FAILED)
        self.assertEqual(
            str(error), runner.PROJECT_LOCAL_CHECKS_RUN_FAILED
        )
        self.assertEqual(
            error.args, (runner.PROJECT_LOCAL_CHECKS_RUN_FAILED,)
        )
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        self.assertNotIn(SYNTHETIC_EXCEPTION, str(error))
        self.assertNotIn(SYNTHETIC_EXCEPTION, repr(error))
        self.assertNotIn(SYNTHETIC_EXCEPTION, repr(error.args))

    def test_an_outcome_read_failure_is_sanitized(self):
        class _ExplodingRunResult:
            @property
            def outcome(self):
                raise RuntimeError(SYNTHETIC_OUTCOME_EXCEPTION)

        def run(*_args, **_kwargs):
            return _ExplodingRunResult()

        with self.assertRaises(runner.ProjectLocalChecksError) as raised:
            runner.run_project_local_checks(
                PROJECT,
                (_local(PASSING_CHECK),),
                REPOSITORY,
                HEAD,
                run=run,
                save=_SaveRecorder(),
            )

        error = raised.exception
        self.assertEqual(error.code, runner.PROJECT_LOCAL_CHECKS_RUN_FAILED)
        self.assertEqual(
            str(error), runner.PROJECT_LOCAL_CHECKS_RUN_FAILED
        )
        self.assertEqual(
            error.args, (runner.PROJECT_LOCAL_CHECKS_RUN_FAILED,)
        )
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        self.assertNotIn(SYNTHETIC_OUTCOME_EXCEPTION, str(error))
        self.assertNotIn(SYNTHETIC_OUTCOME_EXCEPTION, repr(error))
        self.assertNotIn(SYNTHETIC_OUTCOME_EXCEPTION, repr(error.args))


if __name__ == "__main__":
    unittest.main()
