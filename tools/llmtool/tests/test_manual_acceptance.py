"""Tests for interactive manual acceptance prompting."""

import io
import unittest

from llmtool.manual_acceptance import (
    INVALID_HEAD_REFUSAL,
    INVALID_SUMMARY_REFUSAL,
    ManualAcceptanceError,
    NON_TERMINAL_REFUSAL,
    prompt_manual_acceptance,
)
from llmtool.merge_gate_decision import (
    ConfiguredCheck,
    FormalPass,
    HumanAcceptance,
    MERGE_ALLOWED,
    MERGE_KIND_AUTOMATIC,
    MERGE_KIND_MANUAL,
    NotTestedStatus,
    RequiredCheckEvidence,
    TestOutcome,
    decide_merge_gate,
)
from llmtool.project_key import PROJECT_KEY_INVALID, ProjectKeyError

_PROJECT = "demo-project"
_HEAD = "0123456789abcdef0123456789abcdef01234567"
_SHORT_HEAD = _HEAD[:12]
_SUMMARY = "Manual verification completed for release candidate."


class ManualAcceptanceTests(unittest.TestCase):
    def test_exact_match_returns_authorized_human_acceptance(self):
        out = io.StringIO()
        prompts = []

        def fake_input(prompt: str) -> str:
            prompts.append(prompt)
            return f"accept {_PROJECT} {_SHORT_HEAD}"

        result = prompt_manual_acceptance(
            _PROJECT,
            _HEAD,
            _SUMMARY,
            input_fn=fake_input,
            is_terminal=True,
            stdout=out,
        )

        self.assertEqual(
            result,
            HumanAcceptance(
                accepted=True,
                project=_PROJECT,
                head=_HEAD,
                authorized=True,
            ),
        )
        self.assertEqual(len(prompts), 1)
        rendered = out.getvalue()
        self.assertIn(_PROJECT, rendered)
        self.assertIn(_SHORT_HEAD, rendered)
        self.assertIn(_SUMMARY, rendered)

    def test_wrong_key_returns_none(self):
        out = io.StringIO()
        result = prompt_manual_acceptance(
            _PROJECT,
            _HEAD,
            _SUMMARY,
            input_fn=lambda _prompt: f"accept other-project {_SHORT_HEAD}",
            is_terminal=True,
            stdout=out,
        )
        self.assertIsNone(result)

    def test_wrong_head_prefix_returns_none(self):
        out = io.StringIO()
        wrong_prefix = "fedcba987654"
        result = prompt_manual_acceptance(
            _PROJECT,
            _HEAD,
            _SUMMARY,
            input_fn=lambda _prompt: f"accept {_PROJECT} {wrong_prefix}",
            is_terminal=True,
            stdout=out,
        )
        self.assertIsNone(result)

    def test_empty_or_non_exact_answer_returns_none(self):
        for typed in (
            "",
            "   ",
            f" accept {_PROJECT} {_SHORT_HEAD}",
            f"accept {_PROJECT} {_SHORT_HEAD} ",
            f"accept  {_PROJECT} {_SHORT_HEAD}",
            f"ACCEPT {_PROJECT} {_SHORT_HEAD}",
            f"accept {_PROJECT} {_HEAD}",
        ):
            with self.subTest(typed=typed):
                out = io.StringIO()
                result = prompt_manual_acceptance(
                    _PROJECT,
                    _HEAD,
                    _SUMMARY,
                    input_fn=lambda _prompt, value=typed: value,
                    is_terminal=True,
                    stdout=out,
                )
                self.assertIsNone(result)

    def test_end_of_input_and_interrupt_return_none(self):
        for exc_type in (EOFError, KeyboardInterrupt):
            with self.subTest(exc_type=exc_type.__name__):
                out = io.StringIO()

                def raising_input(_prompt: str, err=exc_type) -> str:
                    raise err()

                result = prompt_manual_acceptance(
                    _PROJECT,
                    _HEAD,
                    _SUMMARY,
                    input_fn=raising_input,
                    is_terminal=True,
                    stdout=out,
                )
                self.assertIsNone(result)

    def test_non_terminal_refuses_with_fixed_code_and_never_prompts(self):
        for flag in (False, 0, 1, "true"):
            with self.subTest(flag=flag):
                out = io.StringIO()
                called = False

                def fail_if_called(_prompt: str) -> str:
                    nonlocal called
                    called = True
                    return f"accept {_PROJECT} {_SHORT_HEAD}"

                with self.assertRaises(ManualAcceptanceError) as ctx:
                    prompt_manual_acceptance(
                        _PROJECT,
                        _HEAD,
                        _SUMMARY,
                        input_fn=fail_if_called,
                        is_terminal=flag,
                        stdout=out,
                    )

                self.assertFalse(called)
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(ctx.exception.code, NON_TERMINAL_REFUSAL)
                self.assertEqual(str(ctx.exception), NON_TERMINAL_REFUSAL)
                self.assertNotIn(_PROJECT, str(ctx.exception))
                self.assertNotIn(_SHORT_HEAD, str(ctx.exception))
                self.assertNotIn(_SUMMARY, str(ctx.exception))

    def test_invalid_inputs_refuse_without_values_and_never_prompt(self):
        cases = (
            ("Bad_Key", _HEAD, _SUMMARY, ProjectKeyError, PROJECT_KEY_INVALID),
            (_PROJECT, "0123456789ab", _SUMMARY, ManualAcceptanceError, INVALID_HEAD_REFUSAL),
            (_PROJECT, _HEAD.upper(), _SUMMARY, ManualAcceptanceError, INVALID_HEAD_REFUSAL),
            (_PROJECT, _HEAD[:-1], _SUMMARY, ManualAcceptanceError, INVALID_HEAD_REFUSAL),
            (_PROJECT, _HEAD + "0", _SUMMARY, ManualAcceptanceError, INVALID_HEAD_REFUSAL),
            (_PROJECT, _HEAD + "\n", _SUMMARY, ManualAcceptanceError, INVALID_HEAD_REFUSAL),
            (_PROJECT, None, _SUMMARY, ManualAcceptanceError, INVALID_HEAD_REFUSAL),
            (_PROJECT, _HEAD, "   ", ManualAcceptanceError, INVALID_SUMMARY_REFUSAL),
        )
        for project, head, summary, exc_cls, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                out = io.StringIO()
                called = False

                def fail_if_called(_prompt: str) -> str:
                    nonlocal called
                    called = True
                    return ""

                with self.assertRaises(exc_cls) as ctx:
                    prompt_manual_acceptance(
                        project,
                        head,
                        summary,
                        input_fn=fail_if_called,
                        is_terminal=True,
                        stdout=out,
                    )

                self.assertFalse(called)
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(ctx.exception.code, expected_code)
                self.assertEqual(str(ctx.exception), expected_code)

    def test_unsafe_summary_chars_refuse_before_printing_or_prompting(self):
        # Each character can draw a fake line (another head or another
        # expected answer) on the human's terminal, so the summary is
        # refused with the fixed code before anything is printed.
        unsafe_summaries = (
            # Newline (Cc) injecting a fake expected-answer line.
            f"{_SUMMARY}\naccept {_PROJECT} {_SHORT_HEAD}",
            # Terminal escape sequence (ESC, Cc) injecting a fake head.
            f"{_SUMMARY}\x1b[2K\raccept {_PROJECT} {_SHORT_HEAD}",
            # Carriage return (Cc) rewinding the terminal line.
            f"{_SUMMARY}\rcarry return injected",
            # Bidi override format character (Cf) reversing the text.
            f"{_SUMMARY}\u202ebidi override",
        )
        for summary in unsafe_summaries:
            with self.subTest(summary=summary[:12]):
                out = io.StringIO()
                called = False

                def fail_if_called(_prompt: str) -> str:
                    nonlocal called
                    called = True
                    return f"accept {_PROJECT} {_SHORT_HEAD}"

                with self.assertRaises(ManualAcceptanceError) as ctx:
                    prompt_manual_acceptance(
                        _PROJECT,
                        _HEAD,
                        summary,
                        input_fn=fail_if_called,
                        is_terminal=True,
                        stdout=out,
                    )

                self.assertFalse(called)
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(ctx.exception.code, INVALID_SUMMARY_REFUSAL)
                self.assertEqual(str(ctx.exception), INVALID_SUMMARY_REFUSAL)
                # The refusal never echoes the summary or part of it.
                for part in ("\n", "\r", "\x1b", "\u202e"):
                    self.assertNotIn(part, str(ctx.exception))
                self.assertNotIn("fake", str(ctx.exception))

    def test_summary_with_plain_non_ascii_letter_still_prompts(self):
        out = io.StringIO()
        prompts = []
        summary = "Vérification manuelle terminée für release candidate."

        def fake_input(prompt: str) -> str:
            prompts.append(prompt)
            return f"accept {_PROJECT} {_SHORT_HEAD}"

        result = prompt_manual_acceptance(
            _PROJECT,
            _HEAD,
            summary,
            input_fn=fake_input,
            is_terminal=True,
            stdout=out,
        )

        self.assertIsNotNone(result)
        self.assertEqual(len(prompts), 1)
        self.assertIn(_PROJECT, out.getvalue())
        self.assertIn(_SHORT_HEAD, out.getvalue())
        self.assertIn(summary, out.getvalue())

    def test_produced_record_still_refused_when_required_check_failed(self):
        out = io.StringIO()
        acceptance = prompt_manual_acceptance(
            _PROJECT,
            _HEAD,
            _SUMMARY,
            input_fn=lambda _prompt: f"accept {_PROJECT} {_SHORT_HEAD}",
            is_terminal=True,
            stdout=out,
        )
        self.assertIsNotNone(acceptance)

        decision = decide_merge_gate(
            merge_kind=MERGE_KIND_MANUAL,
            project=_PROJECT,
            head=_HEAD,
            formal_pass=FormalPass(passed=True, head=_HEAD),
            configured_checks=[
                ConfiguredCheck(name="unit", mode="remote", tests=["test_core"]),
            ],
            required_checks=[
                RequiredCheckEvidence(
                    name="unit",
                    state="failed",
                    project=_PROJECT,
                    head=_HEAD,
                    recorded_mode="remote",
                    selected_tests=["test_core"],
                    test_outcomes=[TestOutcome(name="test_core", outcome="failed")],
                ),
            ],
            not_tested=NotTestedStatus(active=False),
            human_acceptance=acceptance,
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, "REQUIRED_CHECK_FAILED")

    def test_produced_record_allows_manual_not_tested_but_forbids_auto_merge(self):
        out = io.StringIO()
        acceptance = prompt_manual_acceptance(
            _PROJECT,
            _HEAD,
            _SUMMARY,
            input_fn=lambda _prompt: f"accept {_PROJECT} {_SHORT_HEAD}",
            is_terminal=True,
            stdout=out,
        )
        self.assertIsNotNone(acceptance)

        auto_decision = decide_merge_gate(
            merge_kind=MERGE_KIND_AUTOMATIC,
            project=_PROJECT,
            head=_HEAD,
            formal_pass=FormalPass(passed=True, head=_HEAD),
            configured_checks=[],
            required_checks=[],
            not_tested=NotTestedStatus(
                active=True,
                scope="manual-only",
                reason="no automated checks configured",
            ),
            human_acceptance=acceptance,
        )
        self.assertFalse(auto_decision.allowed)
        self.assertEqual(auto_decision.code, "NOT_TESTED_AUTO_MERGE_FORBIDDEN")

        manual_decision = decide_merge_gate(
            merge_kind=MERGE_KIND_MANUAL,
            project=_PROJECT,
            head=_HEAD,
            formal_pass=FormalPass(passed=True, head=_HEAD),
            configured_checks=[],
            required_checks=[],
            not_tested=NotTestedStatus(
                active=True,
                scope="manual-only",
                reason="no automated checks configured",
            ),
            human_acceptance=acceptance,
        )
        self.assertTrue(manual_decision.allowed)
        self.assertEqual(manual_decision.code, MERGE_ALLOWED)


if __name__ == "__main__":
    unittest.main()
