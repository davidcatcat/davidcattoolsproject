"""#1019: the usage a run leaves when it ends, with or without model calls.

No model call is an explicit reported zero. Calls that returned no usage stay
UNKNOWN (or PARTIAL beside reported calls), never a count. The agent loop is
the real one; the model, tools, screen and audit log are synthetic stand-ins.
"""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api_agent_gateway.adapters import ModelError  # noqa: E402
from api_agent_gateway.agent import AgentLoop, new_history  # noqa: E402
from api_agent_gateway.contract import BUDGET_EXCEEDED, MODEL_ERROR, POLICY_REFUSED  # noqa: E402

REPORTED_USAGE = {'input_tokens': 40, 'output_tokens': 7}


class _ModelFailure(ModelError):
    def __init__(self, code):
        Exception.__init__(self, code)
        self.code = code


class _Adapter:
    """Return the scripted replies in order; raise a scripted exception."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def call(self, data, timeout):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class _Executor:
    def execute(self, name, arguments):
        return SimpleNamespace(content='{}', tool=name, ok=True, code=None, path=None,
                               changed_path=None, finish=None)


class _Screen:
    def obj(self, value):
        return value, 0

    def text(self, value):
        return value, 0

    def residual(self, value):
        return False


class _Audit:
    def append(self, kind, **fields):
        return None


def _reply(usage, finish_reason='tool_calls'):
    call = {'id': 'call-1', 'type': 'function',
            'function': {'name': 'list_dir', 'arguments': '{"path": "src"}'}}
    return SimpleNamespace(
        served_model='synthetic-model', finish_reason=finish_reason, usage=usage,
        message={'role': 'assistant', 'content': None, 'tool_calls': [call]})


def _run(script=(), *, context_cap=100_000, length_retries=0, **budget_changes):
    budgets = {'max_turns': 8, 'max_wall_seconds': 60,
               'max_tool_result_bytes': 4096, 'max_sent_bytes': 1_000_000}
    budgets.update(budget_changes)
    task = SimpleNamespace(
        task_id='synthetic-task', goal='Synthetic goal.', acceptance=['Synthetic check.'],
        read_paths=['src/'], write_paths=[], findings=[], budgets=budgets)
    profile = SimpleNamespace(
        model='synthetic-model', tool_choice='auto', max_output_tokens=64,
        request_extra={}, context_cap_tokens=context_cap, timeout_seconds=5,
        max_length_retries=length_retries)
    adapter = _Adapter(script)
    loop = AgentLoop(
        task=task, profile=profile, executor=_Executor(), adapter=adapter, audit=_Audit(),
        screener=_Screen(), history=new_history(task), clock=lambda: 0.0,
        persist=lambda _history: None)
    return loop.run(), adapter


class UsageZeroCallsTests(unittest.TestCase):
    def _assert_usage(self, outcome, status, calls, without, tokens):
        self.assertEqual(outcome.usage, {
            'status': status, 'calls': calls, 'calls_without_usage': without,
            'input_tokens': tokens[0], 'output_tokens': tokens[1]})

    def test_budget_end_after_a_reported_call_keeps_the_counts(self):
        outcome, adapter = _run([_reply(dict(REPORTED_USAGE))], max_turns=1)
        self.assertEqual((outcome.status, outcome.code),
                         (BUDGET_EXCEEDED, 'TURN_BUDGET_EXCEEDED'))
        self.assertEqual(adapter.calls, 1)
        self._assert_usage(outcome, 'REPORTED', 1, 0, (40, 7))

    def test_truncated_output_end_keeps_the_counts(self):
        outcome, _adapter = _run([_reply(dict(REPORTED_USAGE), finish_reason='length')])
        self.assertEqual((outcome.status, outcome.code),
                         (BUDGET_EXCEEDED, 'OUTPUT_TRUNCATED'))
        self._assert_usage(outcome, 'REPORTED', 1, 0, (40, 7))

    def test_budget_end_before_the_first_call_reports_an_explicit_zero(self):
        for code, changes in (
                ('CONTEXT_EXHAUSTED', {'context_cap': 65}),
                ('SENT_BYTES_EXCEEDED', {'max_sent_bytes': 1}),
                ('WALL_TIME_EXCEEDED', {'max_wall_seconds': 0}),
                ('TURN_BUDGET_EXCEEDED', {'max_turns': 0})):
            with self.subTest(code=code):
                outcome, adapter = _run(**changes)
                self.assertEqual((outcome.status, outcome.code), (BUDGET_EXCEEDED, code))
                self.assertEqual(adapter.calls, 0)
                self._assert_usage(outcome, 'REPORTED', 0, 0, (0, 0))

    def test_budget_end_after_calls_without_usage_stays_unknown(self):
        outcome, _adapter = _run([_reply(None), _reply(None)], max_turns=2)
        self.assertEqual((outcome.status, outcome.code),
                         (BUDGET_EXCEEDED, 'TURN_BUDGET_EXCEEDED'))
        self._assert_usage(outcome, 'UNKNOWN', 2, 2, (None, None))
        # The estimate stays in the budget record and never becomes usage.
        self.assertGreater(outcome.budget_used['input_tokens'], 0)

    def test_budget_end_with_some_usage_missing_is_partial(self):
        outcome, _adapter = _run([_reply(dict(REPORTED_USAGE)), _reply(None)], max_turns=2)
        self.assertEqual(outcome.status, BUDGET_EXCEEDED)
        self._assert_usage(outcome, 'PARTIAL', 2, 1, (40, 7))

    def test_failed_model_call_stays_unknown(self):
        outcome, _adapter = _run([_ModelFailure('HTTP_500')])
        self.assertEqual((outcome.status, outcome.code), (MODEL_ERROR, 'HTTP_500'))
        self._assert_usage(outcome, 'UNKNOWN', 1, 1, (None, None))

    def test_unexpected_error_inside_a_call_never_reports_zero(self):
        outcome, _adapter = _run([RuntimeError('synthetic failure')])
        self.assertEqual((outcome.status, outcome.code), (POLICY_REFUSED, 'INTERNAL_ERROR'))
        self._assert_usage(outcome, 'UNKNOWN', 1, 1, (None, None))


if __name__ == '__main__':
    unittest.main()
