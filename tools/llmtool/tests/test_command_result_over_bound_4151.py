"""#4151: an oversized command result keeps its call id and failed flag.

A command that prints more than the stream bound in one result used to be
dropped as a whole event, so the Developer record said NO_RESULT although the
command ended. The host filter and the Mac filter now scan such a line as it
arrives and keep only the tool_result's call id and failed flag; nothing else
of the line is held or sent, and a line over the bound that is not a command
result is still discarded as on main.

No SSH, network, host access or provider process: the host filter is the real
host script loaded without running it (test_claude_host_commands_4139), and
the Mac filter is the receipt filter of remote_run_process. Fixed, non-secret
words only (Owner #763 A).
"""

from __future__ import annotations

import json
import unittest

from llmtool import claude_run_commands as commands
from llmtool import remote_run_process as rrp

from test_claude_host_commands_4139 import (
    LIST_COMMAND, RESULT_EVENT, _bash, _bash_result, _events, _host_script_namespace)

BOUND = 4096
MARKER = 'marker-text-inside-an-oversized-command-result'
OVERSIZED = 'x' * (BOUND * 2) + MARKER


def _stream(*events):
    return b''.join(json.dumps(event).encode('utf-8') + b'\n' for event in events)


def _host_filter(bound=BOUND, commands_on=True):
    host = _host_script_namespace()
    return host['_ClaudeStreamFilter'](bound, commands=commands_on)


def _mac_filter(bound=BOUND, commands_on=True):
    return rrp._ClaudeStreamFilter(bound, commands=commands_on)


def _feed(filter_, raw, chunk=512):
    kept = bytearray()
    for start in range(0, len(raw), chunk):
        kept.extend(filter_.feed(raw[start:start + chunk]))
    kept.extend(filter_.finish())
    return bytes(kept)


def _found(kept):
    return commands.collect_commands(_events(kept))


class OversizedResultEndTests(unittest.TestCase):
    def _filters(self):
        return (('host', _host_filter()), ('mac', _mac_filter()))

    def test_a_succeeded_and_a_failed_oversized_result_keep_their_end(self):
        for name, filter_ in self._filters():
            for failed, end in ((False, commands.END_SUCCEEDED),
                                (True, commands.END_FAILED)):
                with self.subTest(filter=name, failed=failed):
                    tool_id = 'toolu_big_failed' if failed else 'toolu_big_ok'
                    raw = _stream(
                        _bash(tool_id, LIST_COMMAND),
                        _bash_result(tool_id, failed, OVERSIZED),
                        RESULT_EVENT)
                    kept = _feed(filter_, raw)
                    self.assertEqual(_found(kept),
                                     [{'command': LIST_COMMAND, 'end': end}])

    def test_only_the_call_id_and_the_failed_flag_cross(self):
        for name, filter_ in self._filters():
            with self.subTest(filter=name):
                raw = _stream(
                    _bash('toolu_big', LIST_COMMAND),
                    _bash_result('toolu_big', True, OVERSIZED),
                    RESULT_EVENT)
                kept = _feed(filter_, raw)
                self.assertNotIn(MARKER.encode('utf-8'), kept)
                self.assertNotIn(OVERSIZED.encode('utf-8'), kept)
                self.assertEqual(_found(kept), [
                    {'command': LIST_COMMAND, 'end': commands.END_FAILED}])

    def test_an_oversized_result_without_a_readable_flag_ends_as_main_ends_it(self):
        result = {'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'toolu_big',
             'content': OVERSIZED}]}}
        for name, filter_ in self._filters():
            with self.subTest(filter=name):
                kept = _feed(filter_, _stream(_bash('toolu_big', LIST_COMMAND), result))
                self.assertEqual(_found(kept), [
                    {'command': LIST_COMMAND, 'end': commands.END_ENDED}])


class _RecordingLineBuf(bytearray):
    """A line buffer that records the most bytes it ever held."""

    def __init__(self):
        super().__init__()
        self.max_len = 0

    def extend(self, data):
        super().extend(data)
        if len(self) > self.max_len:
            self.max_len = len(self)


class BoundedMemoryTests(unittest.TestCase):
    def test_the_filter_never_holds_the_oversized_line_whole(self):
        raw = _stream(
            _bash('toolu_big', LIST_COMMAND),
            _bash_result('toolu_big', False, OVERSIZED),
            RESULT_EVENT)
        for name, filter_ in (('host', _host_filter()), ('mac', _mac_filter())):
            with self.subTest(filter=name):
                held = 0
                for start in range(0, len(raw), 512):
                    filter_.feed(raw[start:start + 512])
                    # The line buffer never passes the amount needed to name
                    # the line; the scan keeps only fixed small state.
                    held = max(held, len(filter_._line_buf))
                    self.assertLessEqual(len(filter_._line_buf), BOUND + 1)
                    scan = filter_._scan
                    if scan is not None:
                        self.assertLessEqual(len(scan._stack), scan.MAX_DEPTH)
                        self.assertLessEqual(len(scan._results), scan.MAX_RESULTS)
                        if scan._buf is not None:
                            self.assertLessEqual(len(scan._buf), scan.MAX_ID_CHARS)
                filter_.finish()
                self.assertLessEqual(held, BOUND + 1)

    def test_a_result_that_passes_the_bound_with_its_newline_is_not_held_whole(self):
        # The part of the line that completes it arrives together with its
        # newline, so the filter must choose the scan before joining anything.
        for failed in (False, True):
            tool_id = 'toolu_big_failed' if failed else 'toolu_big_ok'
            line = (json.dumps(_bash_result(tool_id, failed, OVERSIZED)).encode('utf-8')
                    + b'\n')
            split = BOUND - 1
            first, rest = line[:split], line[split:]
            self.assertGreater(len(rest), BOUND)
            for name, filter_ in (('host', _host_filter()), ('mac', _mac_filter())):
                with self.subTest(filter=name, failed=failed):
                    filter_._line_buf = _RecordingLineBuf()
                    kept = bytearray()
                    kept.extend(filter_.feed(_stream(_bash(tool_id, LIST_COMMAND))))
                    kept.extend(filter_.feed(first))
                    kept.extend(filter_.feed(rest))
                    kept.extend(filter_.finish())
                    # The buffer never held more than the bound plus the byte
                    # that names the line, though the whole line arrived.
                    self.assertLessEqual(filter_._line_buf.max_len, BOUND + 1)
                    end = commands.END_FAILED if failed else commands.END_SUCCEEDED
                    self.assertEqual(_found(bytes(kept)),
                                     [{'command': LIST_COMMAND, 'end': end}])
                    self.assertNotIn(MARKER.encode('utf-8'), kept)


class UnchangedLineTests(unittest.TestCase):
    def test_a_line_over_the_bound_that_is_not_a_command_result_is_discarded(self):
        unknown = {'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'toolu_other',
             'is_error': False, 'content': OVERSIZED}]}}
        system = {'type': 'system', 'subtype': 'init', 'detail': OVERSIZED}
        for name, filter_ in (('host', _host_filter()), ('mac', _mac_filter())):
            with self.subTest(filter=name, line='unknown-id'):
                kept = _feed(filter_, _stream(unknown))
                self.assertEqual(kept, b'')
            with self.subTest(filter=name, line='system'):
                self.assertEqual(_feed(filter_, _stream(system)), b'')

    def test_a_run_without_the_command_tool_filters_as_main_does(self):
        raw = _stream(_bash('toolu_big', LIST_COMMAND),
                      _bash_result('toolu_big', False, OVERSIZED))
        self.assertEqual(_feed(_mac_filter(commands_on=False), raw), b'')

    def test_a_non_result_line_over_the_bound_still_raises_as_main(self):
        raw = _stream(_bash('toolu_big', 'echo ' + 'w' * (BOUND * 2)))
        host = _host_script_namespace()
        filters = (('host', host['_ClaudeStreamFilter'](BOUND, commands=True),
                    host['_ClaudeStreamTooLarge']),
                   ('mac', _mac_filter(), rrp._ClaudeStreamTooLarge))
        for name, filter_, too_large in filters:
            with self.subTest(filter=name):
                with self.assertRaises(too_large):
                    _feed(filter_, raw)


if __name__ == '__main__':
    unittest.main()
