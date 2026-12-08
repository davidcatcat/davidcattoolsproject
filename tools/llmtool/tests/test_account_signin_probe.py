"""Issue #3645: decide, before a Claude start begins, whether the
configured account can sign in.

Pure-decision tests for llmtool/account_signin_probe.py. The probe itself
is never run here; the four plain facts of one finished minimal probe
call are injected directly, and every refusal is a plain return value, so
no mocking of external behaviour is needed. unittest only.
"""

import dataclasses
import inspect
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1])
)

from llmtool import account_signin_probe
from llmtool.account_signin_probe import (
    SigninProbeDecision,
    decide_signin_probe,
)

# Distinct, credential-free unit fixture values.
_ACCOUNT = "acct-signin-probe-unit-7001"
_OTHER_ACCOUNT = "acct-signin-probe-unit-7002"

_ALLOWED = "allowed"
_REFUSED = "refused"
_CODE_SIGNIN_FAILED = "CLAUDE_ACCOUNT_SIGNIN_FAILED"
_CODE_PROBE_UNKNOWN = "CLAUDE_ACCOUNT_PROBE_UNKNOWN"


def _f(*args, **kwargs):
    return decide_signin_probe(*args, **kwargs)


class DecideSigninProbeTests(unittest.TestCase):
    def test_all_sources_are_standard_library_only(self):
        src = inspect.getsource(account_signin_probe)
        third_party = [
            m
            for m in re.findall(
                r"^\s*(?:import|from)\s+([A-Za-z_][A-Za-z0-9_]*)",
                src,
                re.M,
            )
            if m not in sys.stdlib_module_names
        ]
        self.assertEqual(third_party, [])

    def test_module_exposes_one_function_and_one_decision_type(self):
        self.assertEqual(
            sorted(account_signin_probe.__all__),
            ["SigninProbeDecision", "decide_signin_probe"],
        )
        self.assertEqual(account_signin_probe.__all__, ["SigninProbeDecision", "decide_signin_probe"])
        self.assertIs(account_signin_probe.SigninProbeDecision, SigninProbeDecision)
        self.assertIs(account_signin_probe.decide_signin_probe, decide_signin_probe)
        self.assertTrue(callable(decide_signin_probe))

    def test_allowed_when_probe_started_succeeded_and_no_auth_error(self):
        d = _f(_ACCOUNT, True, False, 0, False)
        self.assertIsInstance(d, SigninProbeDecision)
        self.assertEqual(d.status, _ALLOWED)
        self.assertIsNone(d.code)
        self.assertEqual(d.account, _ACCOUNT)

    def test_refused_signin_failed_when_cli_reports_auth_error(self):
        d = _f(_ACCOUNT, True, False, 1, True)
        self.assertEqual(d.status, _REFUSED)
        self.assertEqual(d.code, _CODE_SIGNIN_FAILED)
        self.assertEqual(d.account, _ACCOUNT)

    def test_refused_signin_failed_does_not_depend_on_exit_status(self):
        for exit_status in (0, 1, 41):
            d = _f(_ACCOUNT, True, False, exit_status, True)
            self.assertEqual(d.status, _REFUSED)
            self.assertEqual(d.code, _CODE_SIGNIN_FAILED)

    def test_refused_probe_unknown_when_probe_did_not_start(self):
        for timed_out in (False, True):
            for exit_status in (0, 1):
                d = _f(_ACCOUNT, False, timed_out, exit_status, False)
                self.assertEqual(d.status, _REFUSED)
                self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)
                self.assertEqual(d.account, _ACCOUNT)

    def test_refused_probe_unknown_when_probe_timed_out(self):
        d = _f(_ACCOUNT, True, True, 0, False)
        self.assertEqual(d.status, _REFUSED)
        self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)
        self.assertEqual(d.account, _ACCOUNT)

    def test_refused_probe_unknown_for_any_other_nonzero_exit_status(self):
        for exit_status in (-1, 1, 126, 127, 255):
            d = _f(_ACCOUNT, True, False, exit_status, False)
            self.assertEqual(d.status, _REFUSED)
            self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)
            self.assertEqual(d.account, _ACCOUNT)

    def test_refused_probe_unknown_for_missing_fact(self):
        facts = [(_ACCOUNT, None, False, 0, False),
                 (_ACCOUNT, True, None, 0, False),
                 (_ACCOUNT, True, False, None, False),
                 (_ACCOUNT, True, False, 0, None)]
        for index, f in enumerate(facts):
            with self.subTest(fact_slot=index):
                d = _f(*f)
                self.assertEqual(d.status, _REFUSED)
                self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)
                self.assertEqual(d.account, _ACCOUNT)

    def test_refused_probe_unknown_when_arguments_are_omitted(self):
        omitted_calls = [
            (),
            (_ACCOUNT,),
            (_ACCOUNT, True),
            (_ACCOUNT, True, False),
            (_ACCOUNT, True, False, 0),
        ]
        for index, args in enumerate(omitted_calls):
            with self.subTest(omitted_args=index):
                d = _f(*args)
                self.assertEqual(d.status, _REFUSED)
                self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)
                self.assertEqual(d.account, _ACCOUNT if args else None)
        d = _f(started=True, timed_out=False, exit_status=0, auth_error=False)
        self.assertEqual(d.status, _REFUSED)
        self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)
        self.assertIsNone(d.account)

    def test_refused_probe_unknown_for_wrongly_typed_fact(self):
        facts = [(_ACCOUNT, "true", False, 0, False),
                 (_ACCOUNT, 1, False, 0, False),
                 (_ACCOUNT, "yes", False, 0, False),
                 (_ACCOUNT, True, False, "0", False),
                 (_ACCOUNT, True, False, 0.0, False),
                 (_ACCOUNT, True, False, True, False),
                 (_ACCOUNT, True, False, 0, "no"),
                 (_ACCOUNT, True, False, 0, 0)]
        for index, f in enumerate(facts):
            with self.subTest(fact_slot=index):
                d = _f(*f)
                self.assertEqual(d.status, _REFUSED)
                self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)
                self.assertEqual(d.account, _ACCOUNT)

    def test_exit_status_int_subclass_is_never_allowed(self):
        class PlainIntSubclass(int):
            pass

        class AlwaysZeroInt(int):
            def __eq__(self, other):
                return True

            def __ne__(self, other):
                return False

            __hash__ = int.__hash__

        cases = (
            PlainIntSubclass(0),
            AlwaysZeroInt(0),
            AlwaysZeroInt(1),
            False,
            True,
        )
        for index, exit_status in enumerate(cases):
            with self.subTest(exit_slot=index):
                d = _f(_ACCOUNT, True, False, exit_status, False)
                self.assertEqual(d.status, _REFUSED)
                self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)
                self.assertEqual(d.account, _ACCOUNT)

    def test_exit_status_not_exactly_int_is_never_allowed(self):
        for index, exit_status in enumerate(
            (0.0, "0", b"0", None, [0], (0,), {0: 0}, object(), 0j)
        ):
            with self.subTest(exit_slot=index):
                d = _f(_ACCOUNT, True, False, exit_status, False)
                self.assertNotEqual(d.status, _ALLOWED)
                self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)

    def test_refused_probe_unknown_for_missing_or_wrongly_typed_account_label(self):
        for index, label in enumerate((None, 1, 3.5, "", ["a"], {"a": 1})):
            with self.subTest(label_slot=index):
                d = _f(label, True, False, 0, False)
                self.assertEqual(d.status, _REFUSED)
                self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)
                self.assertIsNone(d.account)
                d2 = _f(label, True, False, 1, True)
                self.assertEqual(d2.status, _REFUSED)
                self.assertEqual(d2.code, _CODE_PROBE_UNKNOWN)
                self.assertIsNone(d2.account)

    def test_decision_keeps_the_account_label_in_its_own_field(self):
        d = _f(_ACCOUNT, True, False, 1, True)
        self.assertIsInstance(d.account, str)
        self.assertEqual(d.account, _ACCOUNT)
        self.assertNotIn(_ACCOUNT, d.status)
        self.assertNotIn(_ACCOUNT, d.code or "")
        d2 = _f(_OTHER_ACCOUNT, True, False, 0, False)
        self.assertEqual(d2.account, _OTHER_ACCOUNT)

    def test_decision_is_immutable(self):
        d = _f(_ACCOUNT, True, False, 0, False)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            d.status = "hacked"
        with self.assertRaises(dataclasses.FrozenInstanceError):
            d.code = "hacked"
        with self.assertRaises(dataclasses.FrozenInstanceError):
            d.account = _OTHER_ACCOUNT

    def test_decision_is_pure_and_deterministic(self):
        d1 = _f(_ACCOUNT, True, False, 1, True)
        d2 = _f(_ACCOUNT, True, False, 1, True)
        self.assertEqual(d1, d2)
        self.assertIsNot(d1, d2)

    def test_never_raises_even_on_hostile_inputs(self):
        class Exploding:
            def __eq__(self, other):
                raise RuntimeError("boom")

            def __repr__(self):
                raise RuntimeError("boom")

        for index, bad in enumerate(
            (
                Exploding(),
                object(),
                Ellipsis,
                b"x",
                (1, 2),
                {"x": 1},
                float("nan"),
                1 + 0j,
                memoryview(b"x"),
            )
        ):
            with self.subTest(value_slot=index):
                for field in (0, 1, 2, 3, 4):
                    args = [_ACCOUNT, True, False, 0, False]
                    args[field] = bad
                    try:
                        d = _f(*args)
                    except Exception as exc:  # pragma: no cover - must not happen
                        self.fail("decide_signin_probe raised %r" % (exc,))
                    self.assertIsInstance(d, SigninProbeDecision)
                    self.assertEqual(d.status, _REFUSED)
                    self.assertIn(d.code, (_CODE_SIGNIN_FAILED, _CODE_PROBE_UNKNOWN))

        for index, label in enumerate((Exploding(), object(), b"x")):
            with self.subTest(label_slot=index):
                try:
                    d = _f(label, True, False, 0, False)
                except Exception as exc:  # pragma: no cover - must not happen
                    self.fail("decide_signin_probe raised %r" % (exc,))
                self.assertEqual(d.status, _REFUSED)
                self.assertEqual(d.code, _CODE_PROBE_UNKNOWN)
                self.assertIsNone(d.account)


class ModuleSourcePinningTests(unittest.TestCase):
    """The module must not contain the account label or any other input
    value: the decision is computed, not copied from its inputs into the
    source."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.src = Path(account_signin_probe.__file__).read_text(encoding="utf-8")

    def test_account_label_not_in_module_source(self):
        self.assertNotIn(_ACCOUNT, self.src)
        self.assertNotIn(_OTHER_ACCOUNT, self.src)

    def test_input_fact_values_not_in_module_source(self):
        for value in ("true", "false", '"0"', "0.0", "exit_status = 0"):
            self.assertNotIn(value, self.src)

    def test_module_performs_no_process_file_network_or_env_access(self):
        for name in (
            "os.",
            "import os",
            "subprocess",
            "socket",
            "http",
            "urlopen",
            "requests",
            "pathlib",
            "Path(",
            "open(",
            "os.environ",
            "os.system",
            "os.path",
            "os.sep",
            "exec",
            "popen",
            "system(",
            "shutil",
            "ftplib",
            "smtplib",
        ):
            self.assertNotIn(name, self.src)

    def test_module_uses_no_random_time_or_logging(self):
        for name in (
            "import time",
            "time.",
            "import random",
            "random",
            "import logging",
            "logging",
            "import uuid",
            "uuid",
        ):
            self.assertNotIn(name, self.src)


if __name__ == "__main__":
    unittest.main()
