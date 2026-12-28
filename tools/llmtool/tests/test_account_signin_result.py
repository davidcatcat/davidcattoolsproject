"""Issue #3645 (part 2): account sign-in facts from a Claude CLI probe result."""

import json
import unittest

from llmtool.account_signin_result import (
    AccountSigninResult,
    parse_account_signin_result,
)


def _success_result(subtype="success", **extra):
    """Assemble a good-run result object as the Claude route on main reads it."""
    fields = {"subtype": subtype}
    fields.update(extra)
    return json.dumps(fields)


class ParseSuccessTests(unittest.TestCase):
    def test_success_result_reads_as_no_error(self):
        parsed = parse_account_signin_result(
            _success_result(is_error=False)
        )
        self.assertEqual(parsed, AccountSigninResult(is_error=False,
                                                      auth_error=False))
        self.assertTrue(parsed.readable)
        self.assertFalse(parsed.is_error)
        self.assertFalse(parsed.auth_error)

    def test_success_result_with_only_required_fields_reads_as_no_error(self):
        # A good run carrying exactly the fields the module relies on
        # (is_error plus the "success" subtype) reads as no error.
        parsed = parse_account_signin_result(
            json.dumps({"is_error": False, "subtype": "success"})
        )
        self.assertEqual(parsed, AccountSigninResult(is_error=False,
                                                      auth_error=False))

    def test_success_result_ignores_surprising_api_error_status(self):
        # A non-error result carries no API error; the status field is
        # irrelevant and auth_error must stay False.
        parsed = parse_account_signin_result(
            _success_result(is_error=False, api_error_status=401)
        )
        self.assertEqual(parsed, AccountSigninResult(is_error=False,
                                                      auth_error=False))


class ParseAuthErrorTests(unittest.TestCase):
    def test_error_result_with_status_401_reads_as_auth_error(self):
        parsed = parse_account_signin_result(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status=401)
        )
        self.assertTrue(parsed.readable)
        self.assertTrue(parsed.is_error)
        self.assertTrue(parsed.auth_error)

    def test_error_result_with_status_403_reads_as_auth_error(self):
        parsed = parse_account_signin_result(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status=403)
        )
        self.assertTrue(parsed.is_error)
        self.assertTrue(parsed.auth_error)


class ParseOtherErrorTests(unittest.TestCase):
    def test_error_result_with_no_status_reads_as_non_auth_error(self):
        parsed = parse_account_signin_result(
            _success_result(subtype="api_error", is_error=True)
        )
        self.assertTrue(parsed.readable)
        self.assertTrue(parsed.is_error)
        self.assertFalse(parsed.auth_error)

    def test_error_result_with_zero_status_reads_as_non_auth_error(self):
        parsed = parse_account_signin_result(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status=0)
        )
        self.assertTrue(parsed.is_error)
        self.assertFalse(parsed.auth_error)

    def test_error_result_with_status_429_reads_as_non_auth_error(self):
        parsed = parse_account_signin_result(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status=429)
        )
        self.assertTrue(parsed.is_error)
        self.assertFalse(parsed.auth_error)

    def test_error_result_with_status_500_reads_as_non_auth_error(self):
        parsed = parse_account_signin_result(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status=500)
        )
        self.assertTrue(parsed.is_error)
        self.assertFalse(parsed.auth_error)

    def test_error_result_with_negative_status_reads_as_non_auth_error(self):
        parsed = parse_account_signin_result(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status=-1)
        )
        self.assertTrue(parsed.is_error)
        self.assertFalse(parsed.auth_error)


class RealProgramShapeTests(unittest.TestCase):
    """The real program sends the "success" subtype on an API error too."""

    def _read(self, **fields):
        return parse_account_signin_result(
            _success_result(type="result", **fields)
        )

    def test_no_credential_error_with_null_or_absent_status(self):
        for fields in ({"api_error_status": None}, {}):
            with self.subTest(fields=fields):
                self.assertEqual(
                    self._read(is_error=True, api_error="no_credential", **fields),
                    AccountSigninResult(is_error=True, auth_error=True),
                )

    def test_other_api_errors_with_null_status_remain_unreadable(self):
        for value in ("other", ["no_credential"]):
            with self.subTest(api_error=value):
                self.assertEqual(
                    self._read(is_error=True, api_error=value, api_error_status=None),
                    AccountSigninResult(is_error=None, auth_error=False),
                )

    def test_success_ignores_no_credential(self):
        self.assertEqual(
            self._read(is_error=False, api_error="no_credential",
                       api_error_status=None),
            AccountSigninResult(is_error=False, auth_error=False),
        )

    def test_error_with_success_subtype_reads_like_every_other_error(self):
        for status, auth_error in ((401, True), (403, True),
                                   (429, False), (500, False)):
            with self.subTest(status=status):
                self.assertEqual(
                    self._read(is_error=True, api_error_status=status),
                    AccountSigninResult(is_error=True, auth_error=auth_error),
                )

    def test_error_with_success_subtype_and_no_status_is_no_auth_error(self):
        self.assertEqual(
            self._read(is_error=True),
            AccountSigninResult(is_error=True, auth_error=False),
        )

    def test_error_with_success_subtype_and_wrong_status_is_unreadable(self):
        for status in (None, "401", 401.0, True):
            with self.subTest(status=status):
                self.assertFalse(
                    self._read(is_error=True, api_error_status=status).readable
                )

    def test_null_status_reads_as_no_error_only_on_a_good_answer(self):
        self.assertEqual(
            self._read(is_error=False, api_error_status=None),
            AccountSigninResult(is_error=False, auth_error=False),
        )
        self.assertFalse(
            self._read(subtype="api_error", is_error=False,
                       api_error_status=None).readable
        )


class UnreadableTests(unittest.TestCase):
    def _assert_unreadable(self, raw):
        parsed = parse_account_signin_result(raw)
        self.assertEqual(parsed, AccountSigninResult(is_error=None,
                                                     auth_error=False))
        self.assertFalse(parsed.readable)
        self.assertIsNone(parsed.is_error)
        self.assertFalse(parsed.auth_error)

    def test_none_is_unreadable(self):
        self._assert_unreadable(None)

    def test_empty_text_is_unreadable(self):
        self._assert_unreadable("")

    def test_non_json_text_is_unreadable(self):
        self._assert_unreadable("Error: request failed")

    def test_json_array_is_unreadable(self):
        self._assert_unreadable(json.dumps(["is_error", False]))

    def test_json_scalar_is_unreadable(self):
        self._assert_unreadable(json.dumps(42))

    def test_json_nested_object_is_unreadable(self):
        self._assert_unreadable(
            json.dumps({"result": {"is_error": False,
                                   "subtype": "success"}})
        )

    def test_missing_is_error_is_unreadable(self):
        self._assert_unreadable(
            _success_result(subtype="success")
        )

    def test_missing_subtype_is_unreadable(self):
        # A result object without the subtype field is not the shape the
        # Claude route reads, even if is_error is present and boolean.
        self._assert_unreadable(json.dumps({"is_error": False}))

    def test_non_string_subtype_integer_is_unreadable(self):
        # A wrongly typed subtype must not turn a 401/403 status into an
        # authentication error.
        self._assert_unreadable(
            json.dumps({"is_error": True, "subtype": 23,
                        "api_error_status": 401})
        )

    def test_non_string_subtype_list_is_unreadable(self):
        self._assert_unreadable(
            json.dumps({"is_error": False, "subtype": []})
        )

    def test_non_error_with_api_error_subtype_is_unreadable(self):
        # is_error false with an "api_error" subtype is a contradictory
        # combination the route classifies as an error; do not guess.
        self._assert_unreadable(
            json.dumps({"is_error": False, "subtype": "api_error"})
        )

    def test_non_error_with_other_subtype_is_unreadable(self):
        self._assert_unreadable(
            json.dumps({"is_error": False,
                        "subtype": "error_during_execution"})
        )

    def test_duplicate_key_is_unreadable(self):
        # The route rejects a result object with a repeated key; the
        # ambiguous value must not be classified.
        self._assert_unreadable(
            '{"is_error": true, "is_error": false, "subtype": "success"}'
        )

    def test_nan_literal_is_unreadable(self):
        # NaN is not valid JSON; it must not turn a 401 status into an
        # authentication error.
        self._assert_unreadable(
            '{"is_error": true, "subtype": "api_error", '
            '"api_error_status": 401, "extra": NaN}'
        )

    def test_infinity_literals_are_unreadable(self):
        for literal in ("Infinity", "-Infinity"):
            with self.subTest(literal=literal):
                self._assert_unreadable(
                    '{"is_error": true, "subtype": "api_error", '
                    '"api_error_status": 401, "extra": %s}' % literal
                )

    def test_success_result_with_non_integer_status_is_unreadable(self):
        # A present non-integer api_error_status is checked even on a
        # success result; it must read as unreadable.
        self._assert_unreadable(
            json.dumps({"is_error": False, "subtype": "success",
                        "api_error_status": "401"})
        )

    def test_non_boolean_is_error_string_is_unreadable(self):
        self._assert_unreadable(
            json.dumps({"is_error": "false", "subtype": "success"})
        )

    def test_non_boolean_is_error_integer_is_unreadable(self):
        self._assert_unreadable(
            json.dumps({"is_error": 1, "subtype": "success"})
        )

    def test_non_boolean_is_error_list_is_unreadable(self):
        self._assert_unreadable(
            json.dumps({"is_error": [], "subtype": "success"})
        )

    def test_non_integer_api_error_status_string_is_unreadable(self):
        self._assert_unreadable(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status="401")
        )

    def test_non_integer_api_error_status_float_is_unreadable(self):
        self._assert_unreadable(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status=401.0)
        )

    def test_non_integer_api_error_status_boolean_is_unreadable(self):
        # A real boolean is never an integer status; this must not read as
        # a 401/403 auth error or as a plain error.
        self._assert_unreadable(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status=True)
        )

    def test_non_integer_api_error_status_none_is_unreadable(self):
        self._assert_unreadable(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status=None)
        )


class RobustnessTests(unittest.TestCase):
    def test_non_string_input_never_raises(self):
        for raw in (0, 42, 4.5, True, ["is_error"],
                    {"is_error": False},
                    b'{"is_error": false, "subtype": "success"}'):
            with self.subTest(raw=raw):
                self._assert_unreadable(raw)

    def _assert_unreadable(self, raw):
        parsed = parse_account_signin_result(raw)
        self.assertEqual(parsed, AccountSigninResult(is_error=None,
                                                     auth_error=False))
        self.assertFalse(parsed.readable)

    def test_very_long_text_never_raises(self):
        # A payload far beyond the decoder's string limit must come back
        # unreadable instead of raising.
        raw = '{"is_error": ' + "x" * (10 * 1024 * 1024) + ", }"
        self._assert_unreadable(raw)
        raw = " " * (10 * 1024 * 1024)
        self._assert_unreadable(raw)

    def test_very_deep_nesting_never_raises(self):
        # Deep nesting hits the recursion limit inside the decoder; the
        # module must absorb it and report unreadable.
        raw = "[" * 100000 + "]" * 100000
        self._assert_unreadable(raw)

    def test_result_value_is_immutable(self):
        parsed = parse_account_signin_result(
            _success_result(subtype="api_error", is_error=True,
                            api_error_status=401)
        )
        with self.assertRaises(AttributeError):
            parsed.is_error = False  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            parsed.auth_error = False  # type: ignore[misc]

    def test_success_and_unreadable_results_distinguishable(self):
        success = parse_account_signin_result(
            _success_result(is_error=False)
        )
        unreadable = parse_account_signin_result(None)
        self.assertNotEqual(success, unreadable)


if __name__ == "__main__":
    unittest.main()
