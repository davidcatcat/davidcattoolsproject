"""#3989: the pure decision step for one TreeGuard status answer.

``decide`` is given the verdict, code and fields that llmtool read from a
status answer, and the name that was asked for.  These tests pin the four
things it can say: the record's state, with the state word; no record;
refused, with the code TreeGuard gave; or not trusted.  They exercise the
real module on in-memory data: no network, no environment, no repository.
"""

import unittest

from llmtool import treeguard_status
from llmtool.treeguard_status import decide, Decision


class StateWordTest(unittest.TestCase):
    NAME = "task1"

    def test_each_of_the_four_words_is_reported(self):
        for word in ("CREATING", "ACTIVE", "RETIRING", "RETIRED"):
            decision = decide("done", "STATUS",
                              {"name": self.NAME, "state": word},
                              self.NAME)
            self.assertEqual(decision, Decision("state", state=word), word)
            self.assertEqual(decision.code, None, word)

    def test_extra_fields_change_nothing_and_are_not_handed_back(self):
        base = {"name": self.NAME, "state": "RETIRING"}
        for extra in (
                {},
                {"generation": 3},
                {"generation": 3, "holder": "me", "lease_expires_at": 1800,
                 "result": "committed", "backup": None},
        ):
            fields = dict(base)
            fields.update(extra)
            decision = decide("done", "STATUS", fields, self.NAME)
            self.assertEqual(decision, Decision("state", state="RETIRING"))
            self.assertEqual(decision.code, None)
            self.assertEqual(set(vars(decision)),
                             {"outcome", "state", "code"})

    def test_fourteen_to_seventeen_fields_change_nothing(self):
        for total in (14, 15, 16, 17):
            fields = dict(name=self.NAME, state="ACTIVE")
            for index in range(total - 2):
                fields["detail_%d" % index] = index
            decision = decide("done", "STATUS", fields, self.NAME)
            self.assertEqual(decision, Decision("state", state="ACTIVE"))
            self.assertEqual(decision.code, None)
            self.assertEqual(set(vars(decision)),
                             {"outcome", "state", "code"})


class RefusalTest(unittest.TestCase):
    NAME = "task1"

    def test_record_not_found_says_no_record(self):
        decision = decide("refused", "RECORD_NOT_FOUND", {}, self.NAME)
        self.assertEqual(decision, Decision("no_record"))
        self.assertEqual(decision.state, None)
        self.assertEqual(decision.code, None)

    def test_any_other_code_is_handed_back_unchanged(self):
        for code in ("LEASE_HELD", "NOT_INTEGRATED"):
            decision = decide("refused", code, {}, self.NAME)
            self.assertEqual(decision, Decision("refused", code=code))
            self.assertEqual(decision.state, None)


class UntrustedTest(unittest.TestCase):
    NAME = "task1"

    def assertUntrusted(self, verdict, code, fields, asked_name, label):
        decision = decide(verdict, code, fields, asked_name)
        self.assertEqual(decision, Decision("untrusted"), label)
        self.assertEqual(decision.state, None, label)
        self.assertEqual(decision.code, None, label)

    def test_another_verdict_is_untrusted(self):
        for verdict in ("untrusted", "DONE", "created"):
            self.assertUntrusted(
                verdict, "STATUS",
                {"name": self.NAME, "state": "ACTIVE"}, self.NAME,
                "the verdict %r" % verdict)

    def test_done_with_another_code_is_untrusted(self):
        for code in ("CREATED", "", None):
            self.assertUntrusted(
                "done", code,
                {"name": self.NAME, "state": "ACTIVE"}, self.NAME,
                "the code %r" % code)

    def test_a_missing_name_is_untrusted(self):
        self.assertUntrusted(
            "done", "STATUS", {"state": "ACTIVE"}, self.NAME,
            "a missing name")

    def test_a_name_that_differs_is_untrusted(self):
        self.assertUntrusted(
            "done", "STATUS",
            {"name": "task2", "state": "ACTIVE"}, self.NAME,
            "a name that differs from the one asked for")

    def test_a_missing_state_is_untrusted(self):
        self.assertUntrusted(
            "done", "STATUS", {"name": self.NAME}, self.NAME,
            "a missing state")

    def test_a_state_that_is_not_a_string_is_untrusted(self):
        for state in (17, b"ACTIVE", None):
            self.assertUntrusted(
                "done", "STATUS",
                {"name": self.NAME, "state": state}, self.NAME,
                "the state %r" % state)

    def test_a_state_that_is_another_word_is_untrusted(self):
        for word in ("active", "CREATED", ""):
            self.assertUntrusted(
                "done", "STATUS",
                {"name": self.NAME, "state": word}, self.NAME,
                "the state word %r" % word)

    def test_a_refused_answer_that_carries_a_field_is_untrusted(self):
        self.assertUntrusted(
            "refused", "RECORD_NOT_FOUND", {"name": self.NAME}, self.NAME,
            "a no record answer with a field")
        self.assertUntrusted(
            "refused", "LEASE_HELD", {"state": "ACTIVE"}, self.NAME,
            "a refused answer with a field")

    def test_a_refused_code_that_is_not_a_non_empty_string(self):
        for code in ("", None):
            self.assertUntrusted(
                "refused", code, {}, self.NAME,
                "the code %r" % code)

    def test_an_asked_name_that_is_not_a_non_empty_string(self):
        self.assertUntrusted(
            "done", "STATUS",
            {"name": "", "state": "ACTIVE"}, "",
            "an empty asked name")
        self.assertUntrusted(
            "refused", "RECORD_NOT_FOUND", {}, None,
            "a missing asked name")

    def test_fields_that_are_not_a_mapping(self):
        self.assertUntrusted("done", "STATUS", None, self.NAME,
                             "missing fields")
        self.assertUntrusted("done", "STATUS", ["name", self.NAME],
                             self.NAME, "a non-mapping fields value")


class InputNotChangedTest(unittest.TestCase):
    NAME = "task1"

    def test_the_input_is_never_changed(self):
        fields = {
            "name": self.NAME,
            "state": "ACTIVE",
            "generation": 3,
            "holder": "me",
            "result": "committed",
        }
        snapshot = dict(fields)
        order = list(fields)
        decide("done", "STATUS", fields, self.NAME)
        self.assertEqual(fields, snapshot)
        self.assertEqual(list(fields), order)

        refused_fields = {}
        decide("refused", "RECORD_NOT_FOUND", refused_fields, self.NAME)
        self.assertEqual(refused_fields, {})

        untrusted_fields = {"name": "task2"}
        decide("refused", "RECORD_NOT_FOUND", untrusted_fields, self.NAME)
        self.assertEqual(untrusted_fields, {"name": "task2"})


if __name__ == '__main__':
    unittest.main()