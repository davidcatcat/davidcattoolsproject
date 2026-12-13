"""#4151: an over-bound command result keeps its call id and failed flag.

Both stream filters, the host script's and the Mac receipt's, read a
tool_result line longer than the stream bound without holding it whole: only
the call id and the failed flag cross, in the compact shape a short result
line keeps. Fixed, non-secret words only (Owner #763 A).
"""

from __future__ import annotations

import json
import unittest

from llmtool import claude_run_commands as commands
from llmtool import remote_run_process as rrp

BOUND = 4096
CHUNK = 512
COMMAND = 'make build'
TEST_COMMAND = 'python3 -m unittest'
TOOL_ID = 'toolu_over_bound'
OTHER_ID = 'toolu_other'
MARKER = 'synthetic-output-marker'
FILLER = MARKER + 'q' * (BOUND * 2)

_MISSING = object()
_HOST_FILTER = None


def _host_filter_class():
    global _HOST_FILTER
    if _HOST_FILTER is None:
        namespace = {'__name__': 'llmtool_host_script_4151'}
        exec(compile(rrp._REMOTE_SCRIPT_TEMPLATE, '<host-script>', 'exec'), namespace)
        _HOST_FILTER = namespace['_ClaudeStreamFilter']
    return _HOST_FILTER


def _factories():
    return (('host', _host_filter_class()), ('mac', rrp._ClaudeStreamFilter))


def _line(*events):
    return b''.join(json.dumps(event).encode('utf-8') + b'\n' for event in events)


def _command_event(tool_id, command):
    return {'type': 'assistant', 'message': {'content': [
        {'type': 'tool_use', 'id': tool_id, 'name': 'Bash',
         'input': {'command': command}}]}}


def _result_event(tool_id, is_error, content, *, flag_last=False):
    block = {'type': 'tool_result', 'tool_use_id': tool_id}
    if flag_last:
        block['content'] = content
        if is_error is not _MISSING:
            block['is_error'] = is_error
    else:
        if is_error is not _MISSING:
            block['is_error'] = is_error
        block['content'] = content
    return {'type': 'user', 'message': {'content': [block]}}


def _feed(receipt, raw):
    out = bytearray()
    for start in range(0, len(raw), CHUNK):
        out.extend(receipt.feed(raw[start:start + CHUNK]))
    out.extend(receipt.finish())
    return bytes(out)


def _events(raw):
    return [json.loads(line) for line in raw.decode('utf-8').splitlines() if line.strip()]


def _record(raw):
    return commands.collect_commands(_events(raw))


class OverBoundCommandResultTests(unittest.TestCase):
    def test_both_filters_record_a_succeeded_and_a_failed_result(self):
        cases = ((TEST_COMMAND, False, commands.END_SUCCEEDED),
                 (COMMAND, True, commands.END_FAILED))
        for name, factory in _factories():
            for command, is_error, end in cases:
                with self.subTest(filter=name, end=end):
                    raw = _line(_command_event(TOOL_ID, command),
                                _result_event(TOOL_ID, is_error, FILLER))
                    kept = _feed(factory(BOUND, commands=True), raw)
                    self.assertEqual(_record(kept),
                                     [{'command': command, 'end': end}])
                    self.assertNotIn(MARKER.encode('utf-8'), kept)
                    self.assertNotIn(b'q' * 64, kept)
                    result_lines = [event for event in _events(kept)
                                    if event.get('type') == 'user']
                    self.assertEqual(len(result_lines), 1)
                    self.assertEqual(result_lines[0]['message']['content'],
                                     [{'type': 'tool_result',
                                       'tool_use_id': TOOL_ID,
                                       'is_error': is_error}])

    def test_a_flag_after_the_bound_is_still_read(self):
        for name, factory in _factories():
            with self.subTest(filter=name):
                raw = _line(_command_event(TOOL_ID, COMMAND),
                            _result_event(TOOL_ID, True, FILLER, flag_last=True))
                kept = _feed(factory(BOUND, commands=True), raw)
                self.assertEqual(_record(kept),
                                 [{'command': COMMAND, 'end': commands.END_FAILED}])
                self.assertNotIn(MARKER.encode('utf-8'), kept)

    def test_the_kept_stream_is_the_same_from_the_host_and_the_mac(self):
        raw = _line(_command_event(TOOL_ID, COMMAND),
                    _result_event(TOOL_ID, True, FILLER))
        host = _feed(_host_filter_class()(BOUND, commands=True), raw)
        mac = _feed(rrp._ClaudeStreamFilter(BOUND, commands=True), raw)
        self.assertEqual(host, mac)

    def test_the_line_buffer_never_grows_past_the_stream_bound(self):
        raw = _line(_command_event(TOOL_ID, COMMAND),
                    _result_event(TOOL_ID, False, FILLER))
        for name, factory in _factories():
            with self.subTest(filter=name):
                receipt = factory(BOUND, commands=True)
                for start in range(0, len(raw), CHUNK):
                    receipt.feed(raw[start:start + CHUNK])
                    self.assertLessEqual(len(receipt._line_buf), BOUND)
                receipt.finish()
                self.assertLessEqual(len(receipt._line_buf), BOUND)

    def test_a_result_line_ending_in_the_chunk_that_crosses_the_bound(self):
        raw = _line(_command_event(TOOL_ID, COMMAND),
                    _result_event(TOOL_ID, True, FILLER))
        # One read ends just under the bound; the next holds the line's end.
        split = raw.index(b'\n') + 1 + (BOUND - 1)
        for name, factory in _factories():
            with self.subTest(filter=name):
                receipt = factory(BOUND, commands=True)
                out = bytearray(receipt.feed(raw[:split]))
                self.assertLessEqual(len(receipt._line_buf), BOUND)
                out.extend(receipt.feed(raw[split:]))
                self.assertLessEqual(len(receipt._line_buf), BOUND)
                out.extend(receipt.finish())
                self.assertEqual(_record(bytes(out)),
                                 [{'command': COMMAND, 'end': commands.END_FAILED}])
                self.assertNotIn(MARKER.encode('utf-8'), out)

    def test_an_over_bound_result_without_a_flag_ends_as_main_ends_it(self):
        cases = (('absent', _MISSING), ('not a bool', None))
        for name, factory in _factories():
            for label, is_error in cases:
                with self.subTest(filter=name, flag=label):
                    raw = _line(_command_event(TOOL_ID, COMMAND),
                                _result_event(TOOL_ID, is_error, FILLER))
                    kept = _feed(factory(BOUND, commands=True), raw)
                    self.assertEqual(
                        _record(kept),
                        [{'command': COMMAND, 'end': commands.END_ENDED}])

    def test_an_over_bound_line_that_is_not_a_kept_command_result_is_dropped(self):
        cases = {
            'other call id': _line(_command_event(TOOL_ID, COMMAND),
                                   _result_event(OTHER_ID, False, FILLER)),
            'not a result': _line({'type': 'system', 'subtype': 'init',
                                   'data': FILLER}),
        }
        for name, factory in _factories():
            for label, raw in cases.items():
                with self.subTest(filter=name, line=label):
                    kept = _feed(factory(BOUND, commands=True), raw)
                    self.assertNotIn(MARKER.encode('utf-8'), kept)
                    if label == 'other call id':
                        self.assertEqual(
                            _record(kept),
                            [{'command': COMMAND, 'end': commands.END_NO_RESULT}])
                    else:
                        self.assertEqual(kept, b'')

    def test_without_the_command_tool_an_over_bound_line_is_dropped_as_on_main(self):
        raw = _line(_command_event(TOOL_ID, COMMAND),
                    _result_event(TOOL_ID, False, FILLER))
        for name, factory in _factories():
            with self.subTest(filter=name):
                self.assertEqual(_feed(factory(BOUND, commands=False), raw), b'')


if __name__ == '__main__':
    unittest.main()
