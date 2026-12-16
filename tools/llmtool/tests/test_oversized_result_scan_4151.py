"""#4151: tests for the bounded streaming oversized user-line result scanner."""

from __future__ import annotations

import json
import unittest

from llmtool.oversized_result_scan import (
    MAX_SCAN_DEPTH,
    MAX_SCAN_TOKEN_BYTES,
    OversizedResultTooLarge,
    OversizedUserResultScanner,
)


def _scan_in_chunks(line_bytes, command_ids, chunk_size=3, max_kept_bytes=None):
    scanner = OversizedUserResultScanner(command_ids, max_kept_bytes=max_kept_bytes)
    for idx in range(0, len(line_bytes), chunk_size):
        scanner.feed(line_bytes[idx:idx + chunk_size])
    return scanner.finish(), scanner


def _build_user_line(blocks, extra_top=None):
    payload = {'type': 'user', 'message': {'role': 'user', 'content': blocks}}
    if extra_top:
        payload.update(extra_top)
    return json.dumps(payload, separators=(',', ':')).encode('utf-8') + b'\n'


class OversizedResultScanTest(unittest.TestCase):
    def test_long_user_line_small_pieces_flag_variants_and_order(self):
        long_escaped_content = ('line \\"quoted\\" \\\\ \\u0041 ok\\n' * 300)
        known = {'toolu_cmd_1'}
        cases = (
            ('before', True, {'type': 'tool_result', 'tool_use_id': 'toolu_cmd_1', 'is_error': True}),
            ('before', False, {'type': 'tool_result', 'tool_use_id': 'toolu_cmd_1', 'is_error': False}),
            ('before', None, {'type': 'tool_result', 'tool_use_id': 'toolu_cmd_1'}),
            ('after', True, {'type': 'tool_result', 'tool_use_id': 'toolu_cmd_1', 'is_error': True}),
            ('after', False, {'type': 'tool_result', 'tool_use_id': 'toolu_cmd_1', 'is_error': False}),
            ('after', None, {'type': 'tool_result', 'tool_use_id': 'toolu_cmd_1'}),
        )
        for position, flag, expected in cases:
            with self.subTest(position=position, flag=flag):
                if position == 'before':
                    raw_block = '{"type":"tool_result","tool_use_id":"toolu_cmd_1",'
                    if flag is not None:
                        raw_block += f'"is_error":{json.dumps(flag)},'
                    raw_block += f'"content":"{long_escaped_content}"}}'
                else:
                    raw_block = f'{{"type":"tool_result","content":"{long_escaped_content}",'
                    if flag is not None:
                        raw_block += f'"is_error":{json.dumps(flag)},'
                    raw_block += '"tool_use_id":"toolu_cmd_1"}'
                line = (
                    b'{"type":"user","message":{"role":"user","content":[' +
                    raw_block.encode('utf-8') +
                    b']}}\n'
                )
                # 3-byte chunks cut inside keys, call id, boolean flag, and escapes.
                result, _ = _scan_in_chunks(line, known, chunk_size=3)
                self.assertEqual(result, [expected])

    def test_multiple_blocks_flag_isolation_and_unknown_id(self):
        known = {'toolu_ok_1', 'toolu_ok_2'}
        padding = 'ok ' * 2000
        blocks = [
            {'type': 'tool_result', 'tool_use_id': 'toolu_unknown', 'is_error': True, 'content': padding},
            {'type': 'tool_result', 'tool_use_id': 'toolu_ok_1', 'is_error': False, 'content': padding},
            {'type': 'text', 'text': padding},
            {'type': 'tool_result', 'tool_use_id': 'toolu_ok_2', 'content': padding},
        ]
        line = _build_user_line(blocks)
        result, _ = _scan_in_chunks(line, known, chunk_size=7)
        self.assertEqual(
            result,
            [
                {'type': 'tool_result', 'tool_use_id': 'toolu_ok_1', 'is_error': False},
                {'type': 'tool_result', 'tool_use_id': 'toolu_ok_2'},
            ],
        )

    def test_nested_and_sibling_result_shaped_text_ignored(self):
        known = {'toolu_real', 'toolu_nested', 'toolu_sibling'}
        nested_payload = [
            {'type': 'tool_result', 'tool_use_id': 'toolu_nested', 'is_error': True},
            {'text': '{"type":"tool_result","tool_use_id":"toolu_nested","is_error":true}'},
        ]
        blocks = [
            {
                'type': 'tool_result',
                'tool_use_id': 'toolu_real',
                'content': nested_payload,
                'is_error': False,
            },
        ]
        extra = {
            'tool_use_result': {
                'type': 'tool_result',
                'tool_use_id': 'toolu_sibling',
                'is_error': True,
            },
        }
        line = _build_user_line(blocks, extra_top=extra)
        result, _ = _scan_in_chunks(line, known, chunk_size=5)
        self.assertEqual(
            result,
            [{'type': 'tool_result', 'tool_use_id': 'toolu_real', 'is_error': False}],
        )

    def test_non_user_early_end_duplicate_key_invalid_constant_and_depth_limit(self):
        known = {'toolu_1'}

        # Non-user line type.
        system_line = (
            b'{"type":"system","message":{"content":[{"type":"tool_result",'
            b'"tool_use_id":"toolu_1","is_error":false}]}}\n'
        )
        self.assertEqual(_scan_in_chunks(system_line, known, chunk_size=5)[0], [])

        # Line that ends early (truncated before root closes).
        truncated = (
            b'{"type":"user","message":{"content":[{"type":"tool_result",'
            b'"tool_use_id":"toolu_1","is_error":false}'
        )
        self.assertEqual(_scan_in_chunks(truncated, known, chunk_size=5)[0], [])

        # Repeated read keys at root, message, and block levels.
        dup_root = (
            b'{"type":"user","type":"user","message":{"content":[{"type":"tool_result",'
            b'"tool_use_id":"toolu_1","is_error":false}]}}\n'
        )
        self.assertEqual(_scan_in_chunks(dup_root, known, chunk_size=5)[0], [])

        dup_message = (
            b'{"type":"user","message":{"content":[],"content":[{"type":"tool_result",'
            b'"tool_use_id":"toolu_1","is_error":false}]}}\n'
        )
        self.assertEqual(_scan_in_chunks(dup_message, known, chunk_size=5)[0], [])

        dup_block = (
            b'{"type":"user","message":{"content":[{"type":"tool_result",'
            b'"tool_use_id":"toolu_1","is_error":true,"is_error":false}]}}\n'
        )
        self.assertEqual(_scan_in_chunks(dup_block, known, chunk_size=5)[0], [])

        # Invalid JSON constant.
        invalid_const = (
            b'{"type":"user","extra":NaN,"message":{"content":[{"type":"tool_result",'
            b'"tool_use_id":"toolu_1","is_error":false}]}}\n'
        )
        self.assertEqual(_scan_in_chunks(invalid_const, known, chunk_size=5)[0], [])

        # Nesting past MAX_SCAN_DEPTH yields nothing.
        # Root (1), message (2), content (3), block (4), plus 61 nested arrays = 65 frames > 64.
        too_deep = b'[' * 61 + b'1' + b']' * 61
        deep_line = (
            b'{"type":"user","message":{"content":[{"type":"tool_result",'
            b'"tool_use_id":"toolu_1","is_error":false,"content":' +
            too_deep +
            b'}]}}\n'
        )
        self.assertEqual(_scan_in_chunks(deep_line, known, chunk_size=11)[0], [])

    def test_held_buffers_bounded_on_oversized_line(self):
        known = {'toolu_1'}
        long_key = 'k' * (MAX_SCAN_TOKEN_BYTES * 8)
        long_val = 'v' * (MAX_SCAN_TOKEN_BYTES * 200)
        long_num = '9' * (MAX_SCAN_TOKEN_BYTES * 20)
        line = (
            b'{"type":"user","' + long_key.encode('ascii') + b'":' + long_num.encode('ascii') +
            b',"message":{"content":[{"type":"tool_result","tool_use_id":"toolu_1",'
            b'"content":"' + long_val.encode('ascii') + b'","is_error":true}]}}\n'
        )
        scanner = OversizedUserResultScanner(known)
        for idx in range(0, len(line), 257):
            scanner.feed(line[idx:idx + 257])
            self.assertLessEqual(len(scanner._token_buf), MAX_SCAN_TOKEN_BYTES)
            self.assertLessEqual(len(scanner._stack), MAX_SCAN_DEPTH)
        result = scanner.finish()
        self.assertEqual(result, [{'type': 'tool_result', 'tool_use_id': 'toolu_1', 'is_error': True}])
        self.assertLessEqual(len(scanner._token_buf), MAX_SCAN_TOKEN_BYTES)
        self.assertLessEqual(len(scanner._stack), MAX_SCAN_DEPTH)
        self.assertLessEqual(len(scanner._root_seen_keys), 2)
        self.assertLessEqual(len(scanner._message_seen_keys), 1)
        self.assertLessEqual(len(scanner._block_seen_keys), 3)

        # Compact kept output exceeding max_kept_bytes raises OversizedResultTooLarge.
        with self.assertRaises(OversizedResultTooLarge):
            _scan_in_chunks(line, known, chunk_size=128, max_kept_bytes=16)
