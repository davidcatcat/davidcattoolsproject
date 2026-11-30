"""Tests for pure Developer handoff binding in review exchange."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import exchange_developer_binding as b
from llmtool.errors import LLMToolError
from llmtool.task_lifecycle import Role


SYNTHETIC_ROOT = '/synthetic/d6/dev-worktree'
SYNTHETIC_LOGICAL_SESSION = 'dev-logical-synthetic-01'
SYNTHETIC_NATIVE_SESSION = 'native-cli-synthetic-01'


def _make_developer(
    role=Role.DEVELOPER,
    root=SYNTHETIC_ROOT,
    session_id=SYNTHETIC_LOGICAL_SESSION,
):
    return SimpleNamespace(role=role, root=root, session_id=session_id)


class ExchangeDeveloperBindingTests(unittest.TestCase):
    def assert_refuses_recipient(self, developer, bound_root, bound_session):
        with self.assertRaises(LLMToolError) as caught:
            b.verify_developer_handoff(developer, bound_root, bound_session)
        self.assertEqual(caught.exception.review_code, 'EXCHANGE_RECIPIENT_INVALID')
        return caught.exception

    def test_passes_with_explicit_logical_session(self):
        dev = _make_developer(session_id=SYNTHETIC_LOGICAL_SESSION)
        result = b.verify_developer_handoff(
            dev, SYNTHETIC_ROOT, SYNTHETIC_LOGICAL_SESSION
        )
        self.assertIsNone(result)

    def test_passes_with_explicit_native_session(self):
        dev = _make_developer(session_id=SYNTHETIC_NATIVE_SESSION)
        result = b.verify_developer_handoff(
            dev, SYNTHETIC_ROOT, SYNTHETIC_NATIVE_SESSION
        )
        self.assertIsNone(result)

    def test_refuses_non_developer_role(self):
        for bad_role in (Role.REVIEWER, None, 'DEVELOPER', 1):
            with self.subTest(role=bad_role):
                self.assert_refuses_recipient(
                    _make_developer(role=bad_role),
                    SYNTHETIC_ROOT,
                    SYNTHETIC_LOGICAL_SESSION,
                )

    def test_refuses_missing_or_mismatched_root(self):
        cases = (
            ('/synthetic/d6/other-worktree', SYNTHETIC_ROOT),
            ('', ''),
            ('   ', '   '),
            (None, SYNTHETIC_ROOT),
            (SYNTHETIC_ROOT, None),
            (Path(SYNTHETIC_ROOT), SYNTHETIC_ROOT),
            (SYNTHETIC_ROOT, Path(SYNTHETIC_ROOT)),
        )
        for dev_root, bound_root in cases:
            with self.subTest(dev_root=dev_root, bound_root=bound_root):
                self.assert_refuses_recipient(
                    _make_developer(root=dev_root),
                    bound_root,
                    SYNTHETIC_LOGICAL_SESSION,
                )

    def test_refuses_empty_missing_or_conflated_session(self):
        cases = (
            (SYNTHETIC_LOGICAL_SESSION, SYNTHETIC_NATIVE_SESSION),
            (SYNTHETIC_NATIVE_SESSION, SYNTHETIC_LOGICAL_SESSION),
            ('', ''),
            ('   ', '   '),
            ('', SYNTHETIC_LOGICAL_SESSION),
            (SYNTHETIC_LOGICAL_SESSION, ''),
            (None, None),
            (123, 123),
        )
        for dev_session, bound_session in cases:
            with self.subTest(dev_session=dev_session, bound_session=bound_session):
                self.assert_refuses_recipient(
                    _make_developer(session_id=dev_session),
                    SYNTHETIC_ROOT,
                    bound_session,
                )

    def test_refuses_malformed_developer_object(self):
        for bad_dev in (
            None,
            {},
            SimpleNamespace(role=Role.DEVELOPER, root=SYNTHETIC_ROOT),
            SimpleNamespace(role=Role.DEVELOPER, session_id=SYNTHETIC_LOGICAL_SESSION),
            SimpleNamespace(root=SYNTHETIC_ROOT, session_id=SYNTHETIC_LOGICAL_SESSION),
        ):
            with self.subTest(developer=bad_dev):
                self.assert_refuses_recipient(
                    bad_dev, SYNTHETIC_ROOT, SYNTHETIC_LOGICAL_SESSION
                )

    def test_refusal_never_exposes_offending_values(self):
        offending_root = 'offending-synthetic-root-marker'
        offending_session = 'offending-synthetic-session-marker'
        offending_role = 'offending-synthetic-role-marker'

        exc_root = self.assert_refuses_recipient(
            _make_developer(root=offending_root),
            SYNTHETIC_ROOT,
            SYNTHETIC_LOGICAL_SESSION,
        )
        exc_session = self.assert_refuses_recipient(
            _make_developer(session_id=offending_session),
            SYNTHETIC_ROOT,
            SYNTHETIC_LOGICAL_SESSION,
        )
        exc_role = self.assert_refuses_recipient(
            _make_developer(role=offending_role),
            SYNTHETIC_ROOT,
            SYNTHETIC_LOGICAL_SESSION,
        )

        for exc, marker in (
            (exc_root, offending_root),
            (exc_session, offending_session),
            (exc_role, offending_role),
        ):
            self.assertNotIn(marker, str(exc))
            self.assertNotIn(marker, repr(exc))

    def test_performs_no_file_process_or_network_io(self):
        dev = _make_developer()
        with patch('builtins.open', side_effect=AssertionError('file io')), \
             patch('os.open', side_effect=AssertionError('os open')), \
             patch('subprocess.Popen', side_effect=AssertionError('spawn')), \
             patch('subprocess.run', side_effect=AssertionError('spawn')), \
             patch('socket.create_connection', side_effect=AssertionError('network')):
            self.assertIsNone(
                b.verify_developer_handoff(
                    dev, SYNTHETIC_ROOT, SYNTHETIC_LOGICAL_SESSION
                )
            )
            self.assert_refuses_recipient(
                _make_developer(session_id=SYNTHETIC_NATIVE_SESSION),
                SYNTHETIC_ROOT,
                SYNTHETIC_LOGICAL_SESSION,
            )


if __name__ == '__main__':
    unittest.main()
