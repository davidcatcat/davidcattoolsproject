"""D6 session pre-launch refusal tests (#3996).

A D6 keeps the first Developer route's session, so a later run there by
another route is refused after it has finished. These tests pin the refusal
before the run, for OpenCode and the home LLM route, and the allowed cases
(no session yet, or a session of the same route).
"""

import copy
import unittest
from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError

_TASK_ID = 'a' * 32
_RUN_ID = 'b' * 32
_HEAD = 'd' * 40
_OPENCODE_SESSION = 'ses_abc123'
_GW_AGENT_SESSION_ID = '0123456789abcdef0123456789abcdef'
_DASHED_SESSION = '01234567-89ab-cdef-0123-456789abcdef'

_ROUTE_AGENT = {'opencode': 'opencode-developer', 'gw-agent': 'gw-agent-developer'}
_ROUTE_DELEGATE = {'opencode': 'run_task_opencode_delegate',
                   'gw-agent': 'run_task_gw_agent_delegate'}


class _Store:
    """Minimal Task fake that records every write."""

    def __init__(self, task):
        self.task = copy.deepcopy(task)
        self.writes = []

    def get(self, _task_id):
        return copy.deepcopy(self.task)

    def compare_and_update(self, _task_id, *, expected, **updates):
        self.writes.append(copy.deepcopy(updates))
        self.task.update(copy.deepcopy(updates))
        return self.get(_task_id)

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected, **updates):
        return self.compare_and_update(task_id, expected=expected, **updates)

    def update(self, _task_id, **updates):
        self.writes.append(copy.deepcopy(updates))
        self.task.update(copy.deepcopy(updates))
        return self.get(_task_id)


def _registration(session, *, agent='developer'):
    return SimpleNamespace(
        task_id='executor-d6', root='/repo/worktree', common_dir='/repo/.git',
        branch='task-branch', trusted_agent_id=agent, session_ref='session-ref',
        native_session_id=session)


def _snapshot():
    return SimpleNamespace(head=_HEAD)


def _task_for(route):
    return {
        'schema_version': 2, 'task_id': _TASK_ID, 'run_id': _RUN_ID,
        'state': 'PM_RESPONDED', 'request': 'Focused task.',
        'response': 'Route to the selected Developer.', 'developer': None,
        'completion': None, 'task_binding': {'contract_digest': 'c' * 64},
        'pm_assignment': {'route': route, 'risk': 'LOW', 'goal': 'Update sample.',
                          'acceptance': ['change is present']},
    }


def _dispatch_args(route):
    values = {
        'task_id': _TASK_ID, 'provider': route,
        'mode': 'direct' if route == 'gw-agent' else 'proposal',
        'selection_source': 'PM', 'executor_task': 'executor-d6',
        'read_path': ['src.py'], 'write_path': ['src.py'],
        'acceptance': ['change is present'],
        'egress_basis': 'Synthetic test context.', 'context_stdin': False,
        'timeout': None, 'repair_packet': None, 'reassign_from': None,
        'background': False,
    }
    if route == 'gw-agent':
        values['data_class'] = 'SYNTHETIC'
    return Namespace(**values)


class D6SessionPrelaunchDecisionTests(unittest.TestCase):
    def test_other_route_refused_and_none_or_same_route_allowed(self):
        cases = (
            ('opencode', _OPENCODE_SESSION, False),
            ('opencode', _GW_AGENT_SESSION_ID, True),
            ('opencode', _DASHED_SESSION, True),
            ('opencode', 'UNKNOWN', True),
            ('opencode', None, False),
            ('opencode', '', False),
            ('gw-agent', _GW_AGENT_SESSION_ID, False),
            ('gw-agent', _OPENCODE_SESSION, True),
            ('gw-agent', _DASHED_SESSION, True),
            ('gw-agent', 'UNKNOWN', False),
            ('gw-agent', None, False),
            ('gw-agent', '', False),
        )
        for route, session, refused in cases:
            with self.subTest(route=route, session=session):
                if refused:
                    with self.assertRaises(LLMToolError) as caught:
                        cli._refuse_other_route_d6_session(_registration(session), route)
                    self.assertEqual(caught.exception.code,
                                     cli.D6_SESSION_OTHER_ROUTE_REFUSED)
                    self.assertTrue(caught.exception.prelaunch_refusal)
                else:
                    self.assertIsNone(
                        cli._refuse_other_route_d6_session(_registration(session), route))


class D6SessionPrelaunchDelegateTests(unittest.TestCase):
    def test_dispatch_with_other_route_session_is_refused_before_run(self):
        cases = (
            ('opencode', _GW_AGENT_SESSION_ID),
            ('gw-agent', _OPENCODE_SESSION),
        )
        for route, session in cases:
            with self.subTest(route=route):
                store = _Store(_task_for(route))
                registration = _registration(session, agent=_ROUTE_AGENT[route])
                runner_name = _ROUTE_DELEGATE[route]
                with patch.object(cli, '_delegate_timeout', return_value=600), \
                     patch.object(cli, '_delegate_d6_binding',
                                  return_value=(registration, _snapshot())), \
                     patch.object(cli, runner_name) as run:
                    with self.assertRaises(LLMToolError) as caught:
                        cli.run_task_delegate(_dispatch_args(route), store=store)

                self.assertEqual(caught.exception.code,
                                 cli.D6_SESSION_OTHER_ROUTE_REFUSED)
                self.assertTrue(caught.exception.prelaunch_refusal)
                run.assert_not_called()
                self.assertEqual(store.writes, [])
                self.assertIsNone(store.task['developer'])

    def test_no_session_or_same_route_dispatch_starts_as_before(self):
        cases = (
            ('opencode', None),
            ('opencode', _OPENCODE_SESSION),
            ('gw-agent', None),
            ('gw-agent', _GW_AGENT_SESSION_ID),
        )
        for route, session in cases:
            with self.subTest(route=route, session=session):
                store = _Store(_task_for(route))
                registration = _registration(session, agent=_ROUTE_AGENT[route])
                runner_name = _ROUTE_DELEGATE[route]
                with patch.object(cli, '_delegate_timeout', return_value=600), \
                     patch.object(cli, '_delegate_d6_binding',
                                  return_value=(registration, _snapshot())), \
                     patch.object(cli, '_check_delegate_repair_cap', return_value=None), \
                     patch.object(cli, '_with_quota_observation',
                                  side_effect=lambda _store, _task_id, call: call()), \
                     patch.object(cli, runner_name, return_value=7) as run:
                    self.assertEqual(
                        cli.run_task_delegate(_dispatch_args(route), store=store), 7)
                run.assert_called_once()


if __name__ == '__main__':
    unittest.main()
