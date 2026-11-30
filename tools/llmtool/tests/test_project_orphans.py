"""Synthetic tests for pure A13.1 project-orphan detection."""

import unittest

from llmtool.project_key import (
    PROJECT_KEY_COLLISION,
    PROJECT_KEY_INVALID,
    ProjectKeyError,
)
from llmtool.project_orphans import find_orphans


class ProjectOrphansTests(unittest.TestCase):
    def assert_refuses(self, code, registered_keys, entry_names):
        with self.assertRaises(ProjectKeyError) as caught:
            find_orphans(registered_keys, entry_names)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)
        return caught.exception

    def test_no_orphans_when_entries_match_registered_keys(self):
        self.assertEqual(find_orphans((), ()), ())
        self.assertEqual(find_orphans(("alpha",), ()), ())
        self.assertEqual(find_orphans(("alpha", "beta-2"), ("alpha", "beta-2")), ())

    def test_reports_unreferenced_entries_as_orphans(self):
        self.assertEqual(
            find_orphans((), ("orphan-a", "orphan-b")),
            ("orphan-a", "orphan-b"),
        )
        self.assertEqual(
            find_orphans(
                ("alpha", "beta-2"),
                ("alpha", "orphan-a", "beta-2", "misc.txt", ".hidden"),
            ),
            ("orphan-a", "misc.txt", ".hidden"),
        )

    def test_accepts_generators_and_preserves_caller_inputs(self):
        registered = ["alpha"]
        entries = ["alpha", "orphan-1"]
        result = find_orphans((k for k in registered), (e for e in entries))
        self.assertEqual(result, ("orphan-1",))
        self.assertEqual(registered, ["alpha"])
        self.assertEqual(entries, ["alpha", "orphan-1"])

    def test_case_folded_twin_raises_collision_not_orphan(self):
        self.assert_refuses(PROJECT_KEY_COLLISION, ("alpha",), ("ALPHA",))
        self.assert_refuses(PROJECT_KEY_COLLISION, ("alpha",), ("alpha", "Alpha"))
        self.assert_refuses(PROJECT_KEY_COLLISION, ("a-1",), ("A-1", "orphan"))

    def test_non_ascii_entry_never_collides_with_ascii_key(self):
        self.assertEqual(
            find_orphans(("k",), ("k", "\u212a", "\u012b")),
            ("\u212a", "\u012b"),
        )

    def test_refuses_invalid_registered_key_without_leaking_value(self):
        sentinel = "BadKey!"
        err = self.assert_refuses(
            PROJECT_KEY_INVALID, (sentinel,), ("orphan",)
        )
        self.assertNotIn(sentinel, str(err))
        self.assert_refuses(PROJECT_KEY_INVALID, (None,), ())
        self.assert_refuses(PROJECT_KEY_INVALID, ("",), ())

    def test_refuses_non_str_entry_name_without_leaking_value(self):
        class StrSub(str):
            pass

        self.assert_refuses(PROJECT_KEY_INVALID, ("alpha",), (None,))
        self.assert_refuses(PROJECT_KEY_INVALID, ("alpha",), (123,))
        self.assert_refuses(PROJECT_KEY_INVALID, ("alpha",), (b"orphan",))
        self.assert_refuses(PROJECT_KEY_INVALID, ("alpha",), (StrSub("orphan"),))

    def test_refuses_non_iterable_or_string_collections(self):
        self.assert_refuses(PROJECT_KEY_INVALID, None, ())
        self.assert_refuses(PROJECT_KEY_INVALID, (), None)
        self.assert_refuses(PROJECT_KEY_INVALID, "alpha", ())
        self.assert_refuses(PROJECT_KEY_INVALID, (), "orphan")
        self.assert_refuses(PROJECT_KEY_INVALID, b"alpha", ())
        self.assert_refuses(PROJECT_KEY_INVALID, (), b"orphan")

    def test_collision_error_does_not_leak_offending_value(self):
        sentinel = "ALPHA"
        err = self.assert_refuses(
            PROJECT_KEY_COLLISION, ("alpha",), ("alpha", sentinel)
        )
        self.assertNotIn(sentinel, str(err))


if __name__ == "__main__":
    unittest.main()
