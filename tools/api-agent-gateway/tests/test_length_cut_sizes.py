"""Length-cut replies are audited by content-free byte sizes only."""
from __future__ import annotations

import json

from helpers import GatewayCase, reply, tool_call


class LengthCutSizeTests(GatewayCase):
    def test_length_reply_audit_records_text_reasoning_and_argument_sizes_only(self):
        text = 'CUT_TEXT_SENTINEL'
        reasoning = 'CUT_REASONING_SENTINEL'
        arguments = 'CUT_ARGUMENT_SENTINEL'
        cut = reply(tool_call('apply_edit', path='src/app.py', old='hello'),
                    content=text, finish_reason='length', reasoning_content=reasoning)
        cut['choices'][0]['message']['tool_calls'][0]['function']['arguments'] = (
            '{"path": "src/app.py", "old": "hello", "new": "' + arguments)
        raw_call = cut['choices'][0]['message']['tool_calls'][0]['function']['arguments']
        self.server.script = [cut, reply(tool_call('finish', summary='completed'))]

        code, result, audit = self.run_task()

        self.assertEqual((code, result['status']), (0, 'DONE'))
        with open(audit) as fh:
            audit_text = fh.read()
        records = [json.loads(line) for line in audit_text.splitlines()]
        call = next(r for r in records if r['type'] == 'model_call' and r['turn'] == 1)
        self.assertEqual(call['finish_reason'], 'length')
        self.assertEqual(call['text_bytes'], len(text.encode('utf-8')))
        self.assertEqual(call['reasoning_bytes'], len(reasoning.encode('utf-8')))
        self.assertEqual(call['tool_argument_bytes'], len(raw_call.encode('utf-8')))
        self.assertEqual(call['tool_calls'], 1)
        for sentinel in (text, reasoning, arguments):
            self.assertNotIn(sentinel, audit_text)
            self.assertNotIn(sentinel, json.dumps(result))
            self.assertNotIn(sentinel.encode(), self.state_bytes())
            self.assertNotIn(sentinel, self.server.all_text())
        self.assert_audit_ok(audit, result)

    def test_length_reply_without_reasoning_field_has_zero_reasoning_size(self):
        self.server.script = [reply(content='cut text', finish_reason='length'),
                              reply(tool_call('finish', summary='completed'))]

        code, result, audit = self.run_task()

        self.assertEqual((code, result['status']), (0, 'DONE'))
        self.assertEqual(result['turns'], 2)
        with open(audit) as fh:
            records = [json.loads(line) for line in fh]
        call = next(r for r in records if r['type'] == 'model_call' and r['turn'] == 1)
        self.assertEqual(call['finish_reason'], 'length')
        self.assertEqual(call['text_bytes'], len(b'cut text'))
        self.assertEqual(call.get('reasoning_bytes', 0), 0)
        self.assertEqual(call['tool_argument_bytes'], 0)
        self.assertEqual(call['tool_calls'], 0)
        self.assert_audit_ok(audit, result)

    def test_non_length_reply_keeps_audit_shape(self):
        self.server.script = [reply(tool_call('finish', summary='completed'),
                                    content='ordinary', reasoning_content='private')]

        code, result, audit = self.run_task()

        self.assertEqual((code, result['status']), (0, 'DONE'))
        with open(audit) as fh:
            records = [json.loads(line) for line in fh]
        call = next(r for r in records if r['type'] == 'model_call' and r['turn'] == 1)
        for key in ('text_bytes', 'reasoning_bytes', 'tool_argument_bytes'):
            self.assertNotIn(key, call)
        self.assert_audit_ok(audit, result)


if __name__ == '__main__':
    import unittest
    unittest.main()
