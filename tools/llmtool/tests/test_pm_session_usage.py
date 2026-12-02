"""#1019 A11c G2: PM session usage sums from synthetic Claude Code JSONL files.

Every fixture is a synthetic file written to a temporary directory. No
credential-shaped value appears (Owner #763 A).
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool import pm_session_usage  # noqa: E402

CONTENT = 'synthetic assistant text must never reach the result'


def _usage_line(model, *, input_tokens=0, output_tokens=0,
                cache_creation=0, cache_read=0, content=CONTENT,
                message_id=None):
    """One synthetic assistant transcript line with a usage block."""
    message = {
        'role': 'assistant',
        'model': model,
        'content': [{'type': 'text', 'text': content}],
        'usage': {
            'input_tokens': input_tokens,
            'output_tokens': output_tokens,
            'cache_creation_input_tokens': cache_creation,
            'cache_read_input_tokens': cache_read,
        },
    }
    if message_id is not None:
        message['id'] = message_id
    return json.dumps({'type': 'assistant', 'message': message})


class SessionUsageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def session(self, lines):
        path = Path(self._tmp.name) / 'session.jsonl'
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return path

    def test_sums_usage_for_one_model(self):
        path = self.session([
            _usage_line('model-a', input_tokens=10, output_tokens=5,
                        cache_creation=2, cache_read=3),
            _usage_line('model-a', input_tokens=1, output_tokens=7,
                        cache_creation=4, cache_read=6),
        ])
        result = pm_session_usage.summarize_session_usage(path)
        self.assertEqual(result, {
            'models': {'model-a': {
                'input_tokens': 11,
                'output_tokens': 12,
                'cache_creation_input_tokens': 6,
                'cache_read_input_tokens': 9,
            }},
            'skipped_lines': 0,
        })

    def test_sums_several_models_separately(self):
        path = self.session([
            _usage_line('model-a', input_tokens=10, output_tokens=1),
            _usage_line('model-b', input_tokens=20, output_tokens=2,
                        cache_read=8),
            _usage_line('model-a', input_tokens=30, output_tokens=3),
        ])
        models = pm_session_usage.summarize_session_usage(path)['models']
        self.assertEqual(set(models), {'model-a', 'model-b'})
        self.assertEqual(models['model-a']['input_tokens'], 40)
        self.assertEqual(models['model-a']['output_tokens'], 4)
        self.assertEqual(models['model-b']['input_tokens'], 20)
        self.assertEqual(models['model-b']['output_tokens'], 2)
        self.assertEqual(models['model-b']['cache_read_input_tokens'], 8)

    def test_repeated_message_id_is_counted_once(self):
        line = _usage_line('model-a', input_tokens=10, output_tokens=5,
                           cache_creation=2, cache_read=3,
                           message_id='msg-synthetic-1')
        result = pm_session_usage.summarize_session_usage(self.session([line, line]))
        self.assertEqual(result['skipped_lines'], 0)
        self.assertEqual(result['models']['model-a'], {
            'input_tokens': 10,
            'output_tokens': 5,
            'cache_creation_input_tokens': 2,
            'cache_read_input_tokens': 3,
        })

    def test_invalid_utf8_line_is_skipped(self):
        path = Path(self._tmp.name) / 'session.jsonl'
        path.write_bytes(
            (_usage_line('model-a', input_tokens=10, output_tokens=5) + '\n')
            .encode('utf-8')
            + b'\xff\xfe{"message": "synthetic bad bytes"}\n'
            + (_usage_line('model-a', input_tokens=1, output_tokens=2) + '\n')
            .encode('utf-8')
        )
        result = pm_session_usage.summarize_session_usage(path)
        self.assertEqual(result['skipped_lines'], 1)
        self.assertEqual(result['models']['model-a']['input_tokens'], 11)
        self.assertEqual(result['models']['model-a']['output_tokens'], 7)

    def test_malformed_lines_are_counted_as_skipped(self):
        path = self.session([
            _usage_line('model-a', input_tokens=10, output_tokens=5),
            '',
            '{not json',
            '[1, 2]',
            json.dumps({'message': {'model': 'model-b'}}),
            json.dumps({'message': {'usage': {'input_tokens': 1}}}),
            json.dumps({'type': 'user',
                        'message': {'role': 'user', 'content': CONTENT}}),
        ])
        result = pm_session_usage.summarize_session_usage(path)
        self.assertEqual(result['skipped_lines'], 5)
        self.assertEqual(set(result['models']), {'model-a'})
        self.assertEqual(result['models']['model-a']['input_tokens'], 10)

    def test_malformed_assistant_message_shape_is_skipped(self):
        path = self.session([
            _usage_line('model-a', input_tokens=10, output_tokens=5),
            json.dumps({'type': 'assistant', 'message': 'bad'}),
            json.dumps({'type': 'assistant', 'message': None}),
        ])
        result = pm_session_usage.summarize_session_usage(path)
        self.assertEqual(result['skipped_lines'], 2)
        self.assertEqual(set(result['models']), {'model-a'})
        self.assertEqual(result['models']['model-a']['input_tokens'], 10)

    def test_non_numeric_usage_values_are_ignored(self):
        path = self.session([json.dumps({'message': {
            'model': 'model-a',
            'content': CONTENT,
            'usage': {
                'input_tokens': '12',
                'output_tokens': True,
                'cache_creation_input_tokens': 4,
                'cache_read_input_tokens': 0,
                'service_tier': 'standard',
            },
        }})])
        result = pm_session_usage.summarize_session_usage(path)
        self.assertEqual(result['skipped_lines'], 0)
        self.assertEqual(result['models']['model-a'], {
            'input_tokens': 0,
            'output_tokens': 0,
            'cache_creation_input_tokens': 4,
            'cache_read_input_tokens': 0,
        })

    def test_malformed_usage_before_valid_same_id_is_skipped(self):
        malformed = json.dumps({'message': {
            'id': 'msg-synthetic-f1',
            'model': 'model-a',
            'content': [{'type': 'text', 'text': CONTENT}],
            'usage': {
                'input_tokens': '12',
                'output_tokens': None,
                'cache_creation_input_tokens': True,
                'cache_read_input_tokens': '3',
            },
        }})
        valid = _usage_line('model-a', input_tokens=7, output_tokens=2,
                            cache_creation=4, cache_read=6,
                            message_id='msg-synthetic-f1')
        result = pm_session_usage.summarize_session_usage(
            self.session([malformed, valid]))
        self.assertEqual(result['skipped_lines'], 1)
        self.assertEqual(result['models']['model-a'], {
            'input_tokens': 7,
            'output_tokens': 2,
            'cache_creation_input_tokens': 4,
            'cache_read_input_tokens': 6,
        })

    def test_result_and_output_contain_no_message_content(self):
        path = self.session([
            _usage_line('model-a', input_tokens=3, output_tokens=4),
            json.dumps({'type': 'user',
                        'message': {'role': 'user', 'content': CONTENT}}),
        ])
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = pm_session_usage.summarize_session_usage(path)
        rendered = json.dumps(result)
        self.assertNotIn(CONTENT, rendered)
        self.assertNotIn('content', rendered)
        self.assertEqual(set(result), {'models', 'skipped_lines'})
        self.assertEqual(set(result['models']), {'model-a'})
        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(stderr.getvalue(), '')

    def test_session_with_no_usage_lines_has_empty_models(self):
        path = self.session([json.dumps({'type': 'summary', 'summary': CONTENT})])
        self.assertEqual(pm_session_usage.summarize_session_usage(path),
                         {'models': {}, 'skipped_lines': 0})


if __name__ == '__main__':
    unittest.main()
