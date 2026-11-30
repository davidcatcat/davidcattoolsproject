"""#1019: a newest message group that compaction cannot remove.

An oversized tool result is truncated and the run continues. An oversized model
reply still ends with CONTEXT_EXHAUSTED, after a content-free audit record. The
agent loop and audit log are the real ones; the model, tools and screen are
synthetic stand-ins.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api_agent_gateway.agent import (AUDIT_GROUP_MAX_ENTRIES, TRUNCATED_RESULT_MAX_BYTES,  # noqa: E402
                                     TRUNCATION_MARKER, AgentLoop, new_history)
from api_agent_gateway.audit import AuditLog, verify  # noqa: E402
from api_agent_gateway.contract import BUDGET_EXCEEDED, DONE  # noqa: E402

CONTEXT_CAP = 4000
MAX_OUTPUT = 64
BIG = 40_000


class _Adapter:
    """Return the scripted replies in order and keep every request body."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def call(self, data, timeout):
        self.requests.append(data)
        return self.script.pop(0)


class _Executor:
    """Answer each non-finish call with the next scripted result text."""

    def __init__(self, results):
        self.results = list(results)

    def execute(self, name, arguments):
        finish = {'summary': 'ok', 'status': 'done'} if name == 'finish' else None
        content = '{}' if finish else self.results.pop(0)
        return SimpleNamespace(content=content, tool=name, ok=True, code=None, path=None,
                               changed_path=None, finish=finish)


class _Screen:
    def obj(self, value):
        return value, 0

    def text(self, value):
        return value, 0

    def residual(self, value):
        return False


class _Audit(AuditLog):
    """The real audit log, with its record-type allow-list, that also keeps what it accepted."""

    def __init__(self, path):
        super().__init__(path)
        self.records = []
        super().append('header')

    def append(self, record_type, **fields):
        digest = super().append(record_type, **fields)
        self.records.append((record_type, fields))
        return digest

    def events(self, event):
        """Fields of the compaction records with this event; None selects removed-group records."""
        return [fields for kind, fields in self.records
                if kind == 'compaction' and fields.get('event') == event]


def _reply(*names, content=None):
    calls = [{'id': f'call-{index}-{name}', 'type': 'function',
              'function': {'name': name, 'arguments': '{"path": "src"}'}}
             for index, name in enumerate(names)]
    return SimpleNamespace(
        served_model='synthetic-model', finish_reason='tool_calls',
        usage={'input_tokens': 1, 'output_tokens': 1},
        message={'role': 'assistant', 'content': content, 'tool_calls': calls})


def _run(script=(), results=(), *, context_cap=CONTEXT_CAP):
    budgets = {'max_turns': 8, 'max_wall_seconds': 60,
               'max_tool_result_bytes': 200_000, 'max_sent_bytes': 1_000_000}
    task = SimpleNamespace(
        task_id='synthetic-task', goal='Synthetic goal.', acceptance=['Synthetic check.'],
        read_paths=['src/'], write_paths=[], findings=[], budgets=budgets)
    profile = SimpleNamespace(
        model='synthetic-model', tool_choice='auto', max_output_tokens=MAX_OUTPUT,
        request_extra={}, context_cap_tokens=context_cap, timeout_seconds=5,
        max_length_retries=0)
    adapter = _Adapter(script)
    with tempfile.TemporaryDirectory() as temp:
        path = os.path.join(temp, 'audit.jsonl')
        audit = _Audit(path)
        try:
            loop = AgentLoop(
                task=task, profile=profile, executor=_Executor(results), adapter=adapter, audit=audit,
                screener=_Screen(), history=new_history(task), clock=lambda: 0.0,
                persist=lambda _history: None)
            outcome = loop.run()
        finally:
            audit.close()
        verify(path)  # raises on a broken chain
    return outcome, loop, adapter, audit


def _tool_contents(data):
    return [m['content'] for m in json.loads(data)['messages'] if m['role'] == 'tool']


class TruncatedToolResultTests(unittest.TestCase):
    def _assert_truncated(self, content, original):
        """Return the kept text of a truncated result after checking the marker."""
        kept = content[:content.rindex('\n[TRUNCATED BY GATEWAY: ')]
        self.assertTrue(original.startswith(kept))
        omitted = len(original.encode('utf-8')) - len(kept.encode('utf-8'))
        self.assertEqual(content, kept + TRUNCATION_MARKER.format(omitted=omitted))
        self.assertLessEqual(len(kept.encode('utf-8')), TRUNCATED_RESULT_MAX_BYTES)
        return kept

    def _assert_continued(self, outcome, adapter, audit, context_cap=CONTEXT_CAP):
        self.assertEqual((outcome.status, outcome.code), (DONE, None))
        self.assertEqual(audit.events('context_exhausted'), [])
        for data in adapter.requests:
            self.assertLessEqual(len(data) / 4 + MAX_OUTPUT, context_cap)

    def test_oversized_result_is_truncated_and_the_run_continues(self):
        original = 'x' * BIG
        outcome, loop, adapter, audit = _run(
            [_reply('read_file'), _reply('finish')], [original])
        self._assert_continued(outcome, adapter, audit)
        self.assertEqual(len(adapter.requests), 2)
        [content] = _tool_contents(adapter.requests[1])
        kept = self._assert_truncated(content, original)
        self.assertEqual(len(kept), TRUNCATED_RESULT_MAX_BYTES)
        # The stored history holds the same bounded form.
        self.assertEqual(loop.hist['groups'][0][1]['content'], content)
        self.assertEqual(audit.events('tool_result_truncated'), [{
            'event': 'tool_result_truncated', 'turn': 1, 'truncated_results': 1,
            'omitted_bytes': BIG - len(kept), 'kept_bytes_limit': TRUNCATED_RESULT_MAX_BYTES}])

    def test_tight_cap_keeps_less_of_the_result(self):
        original = 'x' * BIG
        outcome, _loop, adapter, audit = _run(
            [_reply('read_file'), _reply('finish')], [original], context_cap=1500)
        self._assert_continued(outcome, adapter, audit, context_cap=1500)
        [content] = _tool_contents(adapter.requests[1])
        kept = self._assert_truncated(content, original)
        self.assertLess(len(kept), TRUNCATED_RESULT_MAX_BYTES)

    def test_cut_inside_a_character_counts_it_as_omitted(self):
        # One ASCII byte first, so the byte limit falls inside a two-byte character.
        original = 'a' + 'é' * BIG
        # The request body escapes each such character, so this test needs a larger cap.
        outcome, _loop, adapter, audit = _run(
            [_reply('read_file'), _reply('finish')], [original], context_cap=6000)
        self._assert_continued(outcome, adapter, audit, context_cap=6000)
        [content] = _tool_contents(adapter.requests[1])
        kept = self._assert_truncated(content, original)
        self.assertEqual(len(kept.encode('utf-8')), TRUNCATED_RESULT_MAX_BYTES - 1)

    def test_only_large_results_of_the_newest_group_are_cut(self):
        first, second = 'x' * BIG, 'y' * BIG
        outcome, _loop, adapter, audit = _run(
            [_reply('read_file', 'list_dir', 'grep'), _reply('finish')], [first, '{}', second])
        self._assert_continued(outcome, adapter, audit)
        contents = _tool_contents(adapter.requests[1])
        self._assert_truncated(contents[0], first)
        self.assertEqual(contents[1], '{}')
        self._assert_truncated(contents[2], second)
        self.assertEqual(audit.events('tool_result_truncated')[0]['truncated_results'], 2)

    def test_older_groups_are_compacted_before_the_newest_result_is_cut(self):
        original = 'x' * BIG
        outcome, _loop, adapter, audit = _run(
            [_reply('list_dir'), _reply('read_file'), _reply('finish')], ['{}', original])
        self._assert_continued(outcome, adapter, audit)
        self.assertEqual(len(audit.events(None)), 1)
        [content] = _tool_contents(adapter.requests[2])
        self._assert_truncated(content, original)


class ContextExhaustedTests(unittest.TestCase):
    def _assert_exhausted(self, outcome):
        self.assertEqual((outcome.status, outcome.code), (BUDGET_EXCEEDED, 'CONTEXT_EXHAUSTED'))

    def test_oversized_model_reply_ends_the_run_with_a_content_free_record(self):
        reply_text = 'REPLYMARK' * 5000
        outcome, _loop, adapter, audit = _run(
            [_reply('read_file', content=reply_text)], ['RESULTMARK'])
        self._assert_exhausted(outcome)
        self.assertEqual(len(adapter.requests), 1)
        self.assertEqual(audit.records[-1][0], 'compaction')
        [record] = audit.events('context_exhausted')
        self.assertEqual(audit.records[-1][1], record)
        self.assertEqual((record['turn'], record['context_cap_tokens'], record['max_output_tokens']),
                         (1, CONTEXT_CAP, MAX_OUTPUT))
        self.assertGreater(record['request_estimate_tokens'] + MAX_OUTPUT, CONTEXT_CAP)
        self.assertEqual((record['group_count'], record['newest_group_messages']), (1, 2))
        self.assertGreater(record['newest_group_bytes'], len(reply_text))
        assistant, tool = record['newest_group']
        self.assertEqual((assistant['role'], assistant['tools']), ('assistant', ['read_file']))
        self.assertEqual((tool['role'], tool['tools']), ('tool', ['read_file']))
        self.assertGreater(assistant['bytes'], len(reply_text))
        self.assertLess(tool['bytes'], 200)
        text = json.dumps(record)
        for content in ('REPLYMARK', 'RESULTMARK', '"src"', 'call-0', 'Synthetic goal'):
            self.assertNotIn(content, text)

    def test_oversized_reply_leaves_a_large_result_unchanged(self):
        original = 'x' * BIG
        outcome, loop, _adapter, audit = _run(
            [_reply('read_file', content='z' * BIG)], [original])
        self._assert_exhausted(outcome)
        self.assertEqual(loop.hist['groups'][-1][1]['content'], original)
        self.assertEqual(audit.events('tool_result_truncated'), [])
        [record] = audit.events('context_exhausted')
        self.assertGreater(record['newest_group'][1]['bytes'], BIG)

    def test_model_chosen_tool_name_is_not_recorded(self):
        outcome, _loop, _adapter, audit = _run(
            [_reply('NAMEMARK', content='z' * BIG)], ['{}'])
        self._assert_exhausted(outcome)
        [record] = audit.events('context_exhausted')
        self.assertEqual([m['tools'] for m in record['newest_group']], [['unknown'], ['unknown']])
        self.assertNotIn('NAMEMARK', json.dumps(record))

    def test_record_lists_are_bounded(self):
        count = AUDIT_GROUP_MAX_ENTRIES + 8
        outcome, _loop, _adapter, audit = _run(
            [_reply(*['list_dir'] * count, content='z' * BIG)], ['{}'] * count)
        self._assert_exhausted(outcome)
        [record] = audit.events('context_exhausted')
        self.assertEqual(record['newest_group_messages'], count + 1)
        self.assertEqual(len(record['newest_group']), AUDIT_GROUP_MAX_ENTRIES)
        self.assertEqual(len(record['newest_group'][0]['tools']), AUDIT_GROUP_MAX_ENTRIES)

    def test_end_before_the_first_call_records_an_empty_group(self):
        outcome, _loop, adapter, audit = _run(context_cap=MAX_OUTPUT + 1)
        self._assert_exhausted(outcome)
        self.assertEqual(adapter.requests, [])
        [record] = audit.events('context_exhausted')
        self.assertEqual((record['turn'], record['group_count'], record['newest_group']), (0, 0, []))


if __name__ == '__main__':
    unittest.main()
