"""Unit tests for pure fail-closed exchange reviewer binding."""

import importlib
import unittest
from dataclasses import dataclass, replace
from unittest.mock import patch

from llmtool import exchange_reviewer_binding as b
from llmtool.errors import LLMToolError
from llmtool.task_lifecycle import Role


@dataclass(frozen=True)
class _SyntheticAgent:
    agent_id: str
    role: object
    root: str
    session_id: str


BOUND_ROOT = '/synthetic/d6/reviewer-root'
BOUND_SESSION = 'synthetic-reviewer-session-001'


def _valid_pair():
    developer = _SyntheticAgent(
        agent_id='synthetic-developer-agent',
        role=Role.DEVELOPER,
        root='/synthetic/d6/developer-root',
        session_id='synthetic-developer-session-001',
    )
    reviewer = _SyntheticAgent(
        agent_id='synthetic-reviewer-agent',
        role=Role.REVIEWER,
        root=BOUND_ROOT,
        session_id=BOUND_SESSION,
    )
    return reviewer, developer, (developer,)


class ExchangeReviewerBindingTests(unittest.TestCase):
    def _assert_rejected(self, reviewer, developer, authored_by, bound_root, bound_session):
        with self.assertRaises(LLMToolError) as caught:
            b.validate_reviewer_binding(
                reviewer,
                developer,
                authored_by,
                bound_root,
                bound_session,
            )
        self.assertEqual(caught.exception.review_code, 'EXCHANGE_RECIPIENT_INVALID')
        return caught.exception

    def test_valid_binding_passes(self):
        reviewer, developer, authored_by = _valid_pair()
        result = b.validate_reviewer_binding(
            reviewer,
            developer,
            authored_by,
            BOUND_ROOT,
            BOUND_SESSION,
        )
        self.assertIsNone(result)

    def test_rejects_wrong_or_missing_reviewer_role(self):
        reviewer, developer, authored_by = _valid_pair()
        for bad_role in (Role.DEVELOPER, 'REVIEWER', None, object()):
            with self.subTest(bad_role=bad_role):
                self._assert_rejected(
                    replace(reviewer, role=bad_role),
                    developer,
                    authored_by,
                    BOUND_ROOT,
                    BOUND_SESSION,
                )

    def test_rejects_unequal_or_empty_root(self):
        reviewer, developer, authored_by = _valid_pair()
        cases = (
            ('/synthetic/d6/other-root', BOUND_ROOT),
            ('', ''),
            ('   ', '   '),
            (None, BOUND_ROOT),
            (BOUND_ROOT, ''),
            (BOUND_ROOT, None),
        )
        for rev_root, expected_root in cases:
            with self.subTest(rev_root=rev_root, expected_root=expected_root):
                self._assert_rejected(
                    replace(reviewer, root=rev_root),
                    developer,
                    authored_by,
                    expected_root,
                    BOUND_SESSION,
                )

    def test_rejects_unequal_or_empty_session(self):
        reviewer, developer, authored_by = _valid_pair()
        cases = (
            ('synthetic-other-session', BOUND_SESSION),
            ('', ''),
            ('   ', '   '),
            (None, BOUND_SESSION),
            (BOUND_SESSION, ''),
            (BOUND_SESSION, '   '),
            (BOUND_SESSION, None),
            ('synthetic-reviewer-session-001 ', BOUND_SESSION),
        )
        for rev_session, expected_session in cases:
            with self.subTest(rev_session=rev_session, expected_session=expected_session):
                self._assert_rejected(
                    replace(reviewer, session_id=rev_session),
                    developer,
                    authored_by,
                    BOUND_ROOT,
                    expected_session,
                )

    def test_rejects_same_developer_and_reviewer_agent_or_empty_agent_id(self):
        reviewer, developer, authored_by = _valid_pair()
        same_agent_dev = replace(developer, agent_id=reviewer.agent_id)
        self._assert_rejected(
            reviewer,
            same_agent_dev,
            (same_agent_dev,),
            BOUND_ROOT,
            BOUND_SESSION,
        )
        for bad_id in ('', '   ', None):
            with self.subTest(bad_id=bad_id):
                self._assert_rejected(
                    replace(reviewer, agent_id=bad_id),
                    developer,
                    authored_by,
                    BOUND_ROOT,
                    BOUND_SESSION,
                )
                bad_dev = replace(developer, agent_id=bad_id)
                self._assert_rejected(
                    reviewer,
                    bad_dev,
                    (bad_dev,),
                    BOUND_ROOT,
                    BOUND_SESSION,
                )

    def test_rejects_developer_not_in_authored_by(self):
        reviewer, developer, _ = _valid_pair()
        other_dev = replace(developer, agent_id='synthetic-other-developer')
        for bad_authored_by in ((), None, (other_dev,), (reviewer,), 'synthetic-developer-agent', 123):
            with self.subTest(bad_authored_by=bad_authored_by):
                self._assert_rejected(
                    reviewer,
                    developer,
                    bad_authored_by,
                    BOUND_ROOT,
                    BOUND_SESSION,
                )

    def test_rejects_none_agents(self):
        reviewer, developer, authored_by = _valid_pair()
        self._assert_rejected(None, developer, authored_by, BOUND_ROOT, BOUND_SESSION)
        self._assert_rejected(reviewer, None, authored_by, BOUND_ROOT, BOUND_SESSION)

    def test_refusal_never_shows_offending_values(self):
        reviewer, developer, authored_by = _valid_pair()
        offending_root = '/synthetic/offending-root-marker'
        offending_session = 'synthetic-offending-session-marker'
        offending_agent = 'synthetic-offending-agent-marker'
        bad_reviewer = replace(
            reviewer,
            agent_id=offending_agent,
            root=offending_root,
            session_id=offending_session,
        )
        exc = self._assert_rejected(
            bad_reviewer,
            developer,
            authored_by,
            BOUND_ROOT,
            BOUND_SESSION,
        )
        rendered = f'{exc!r} {exc}'
        for marker in (offending_root, offending_session, offending_agent, BOUND_ROOT, BOUND_SESSION):
            self.assertNotIn(marker, rendered)

    def test_no_file_subprocess_or_network_access(self):
        saved = dict(vars(b))

        def restore():
            namespace = vars(b)
            namespace.clear()
            namespace.update(saved)

        self.addCleanup(restore)
        reviewer, developer, authored_by = _valid_pair()
        with patch('subprocess.Popen', side_effect=AssertionError('spawn')), \
             patch('subprocess.run', side_effect=AssertionError('spawn')), \
             patch('socket.create_connection', side_effect=AssertionError('network')):
            importlib.reload(b)
            with patch('builtins.open', side_effect=AssertionError('file')):
                b.validate_reviewer_binding(
                    reviewer,
                    developer,
                    authored_by,
                    BOUND_ROOT,
                    BOUND_SESSION,
                )


if __name__ == '__main__':
    unittest.main()
