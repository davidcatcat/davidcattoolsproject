"""#4199: the store validates a Developer run's ``test_requests`` field.

A record without the field stays exactly as on main. A record with it is
accepted only for a Claude or OpenCode run and only when the value is the
record ``test_request_record`` itself accepts; anything else is refused with
that module's fixed code. Nothing writes the field yet.
"""

import unittest

from llmtool import task_store
from llmtool import test_request_record as record
from llmtool.errors import LLMToolError


DIGEST = "a" * 64


def _built(*results):
    return record.build_test_request_record(results)


class StoreFieldTests(unittest.TestCase):
    def _developer(self, provider_profile="claude", **changes):
        developer = {"provider_profile": provider_profile}
        developer.update(changes)
        return developer

    def test_claude_and_opencode_accept_an_empty_record_and_one_result(self):
        values = (_built(), _built((0, DIGEST)), _built((1, "b" * 64)))
        for profile in ("claude", "opencode"):
            for value in values:
                with self.subTest(provider_profile=profile, value=value):
                    task_store._check_developer_test_requests(
                        self._developer(profile, test_requests=value))
        self.assertIn("test_requests", task_store._DEVELOPER_OPTIONAL_FIELDS)

    def test_a_record_without_the_field_passes_for_every_route(self):
        for profile in ("claude", "opencode", "agy", "gw-agent", "codex",
                        "company-gw"):
            with self.subTest(provider_profile=profile):
                task_store._check_developer_test_requests(
                    self._developer(profile))

    def test_other_shapes_are_refused_with_the_fixed_record_code(self):
        valid = _built((0, DIGEST))
        bad = (
            {"count": 2, "results": []},
            {"count": 1, "results": [{"exit_code": 0}]},
            dict(valid, other=1),
            [],
        )
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(LLMToolError) as caught:
                    task_store._check_developer_test_requests(
                        self._developer(test_requests=value))
                self.assertEqual(caught.exception.task_store_error_code,
                                 record.RECORD_ERROR_CODE)

    def test_the_field_on_another_developer_route_is_refused(self):
        value = _built((0, DIGEST))
        for profile in ("agy", "gw-agent", "codex", "company-gw"):
            with self.subTest(provider_profile=profile):
                with self.assertRaises(LLMToolError) as caught:
                    task_store._check_developer_test_requests(
                        self._developer(profile, test_requests=value))
                self.assertEqual(caught.exception.task_store_error_code,
                                 record.RECORD_ERROR_CODE)


if __name__ == "__main__":
    unittest.main()
