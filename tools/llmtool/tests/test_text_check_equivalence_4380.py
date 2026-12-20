"""Equivalence tests for ASCII fast paths in action_contract and task_store text checks."""

import unicodedata
import unittest
from unittest.mock import patch

from llmtool import action_contract, task_store
from llmtool.errors import LLMToolError


def _ref_action_text(value, limit=action_contract.MAX_PATH_BYTES):
    if type(value) is not str or not value or len(value) > limit:
        raise LLMToolError('action contract invalid; details omitted')
    try:
        if len(value.encode('utf-8')) > limit:
            raise LLMToolError('action contract invalid; details omitted')
    except UnicodeError:
        raise LLMToolError('action contract invalid; details omitted')
    if any(ord(c) < 32 or 127 <= ord(c) <= 159 or unicodedata.category(c) == 'Cf'
           for c in value):
        raise LLMToolError('action contract invalid; details omitted')
    return value


def _ref_valid_reported_text(value, limit, sensitive):
    if type(value) is not str or not value.strip():
        return False
    try:
        if len(value.encode('utf-8')) > limit:
            return False
    except UnicodeError:
        return False
    return (not any((ord(char) < 32 and char not in '\t\n\r') or
                    127 <= ord(char) <= 159 or
                    unicodedata.category(char) == 'Cf' for char in value) and
            not sensitive(value))


def _ref_scope_advice_text(value, limit, sensitive):
    return (type(value) is str and 1 <= len(value) <= limit and value == value.strip() and
            all(char.isprintable() for char in value) and
            not any(unicodedata.category(char) == 'Cf' for char in value) and
            not sensitive(value))


def _sample_inputs():
    cases = [
        # Non-strings
        None,
        123,
        b'abc',
        ['abc'],
        # Empty and whitespace
        '',
        ' ',
        '\t',
        '\n',
        '\r',
        '  \t\n\r  ',
        ' abc',
        'abc ',
        ' abc ',
        # Ordinary ASCII text
        'a',
        'hello world',
        'path/to/file.py',
        'line1\tcol2\nline2\r\nline3',
        'x' * 9,
        'x' * 10,
        'x' * 11,
        # C1 controls
        '\x80',
        'a\x80b',
        'a\x85b',
        'a\x9fb',
        # Cf characters: soft hyphen and zero-width joiner
        '\u00ad',
        'a\u00adb',
        '\u200d',
        'a\u200db',
        # Other non-ASCII text (including multi-byte UTF-8 and lone surrogate)
        'café',
        ' café ',
        '日本語',
        'αβγδεζ',
        '\ud800',
        'a\ud800b',
    ]
    # Every ASCII codepoint 0..127 standalone and embedded
    for code in range(128):
        ch = chr(code)
        cases.append(ch)
        cases.append(f'a{ch}b')
    return cases


class TextCheckEquivalenceTests(unittest.TestCase):
    def test_action_contract_text_equivalence(self):
        cases = _sample_inputs()
        for limit in (0, 1, 5, 10, action_contract.MAX_PATH_BYTES):
            for value in cases:
                with self.subTest(value=value, limit=limit):
                    try:
                        expected = _ref_action_text(value, limit)
                    except LLMToolError:
                        with self.assertRaises(LLMToolError):
                            action_contract._text(value, limit)
                    else:
                        self.assertEqual(action_contract._text(value, limit), expected)

    def test_valid_reported_text_equivalence(self):
        cases = _sample_inputs()
        for sensitive_flag in (False, True):
            sensitive = lambda _v, flag=sensitive_flag: flag
            for limit in (0, 1, 5, 10, 64):
                with patch.object(task_store, '_emitted_sensitive', side_effect=sensitive):
                    for value in cases:
                        with self.subTest(value=value, limit=limit, sensitive=sensitive_flag):
                            expected = _ref_valid_reported_text(value, limit, sensitive)
                            self.assertIs(task_store._valid_reported_text(value, limit), expected)

    def test_scope_advice_text_equivalence(self):
        cases = _sample_inputs()
        for sensitive_flag in (False, True):
            sensitive = lambda _v, flag=sensitive_flag: flag
            for limit in (0, 1, 5, 10, 64):
                with patch.object(task_store, '_emitted_sensitive', side_effect=sensitive):
                    for value in cases:
                        with self.subTest(value=value, limit=limit, sensitive=sensitive_flag):
                            expected = _ref_scope_advice_text(value, limit, sensitive)
                            self.assertIs(task_store._scope_advice_text(value, limit), expected)

    def test_sensitive_screen_call_behavior_preserved(self):
        calls = []

        def record_sensitive(value):
            calls.append(value)
            return value == 'flagged-ascii' or value == 'flagged-café'

        with patch.object(task_store, '_emitted_sensitive', side_effect=record_sensitive):
            self.assertTrue(task_store._valid_reported_text('plain-ascii', 64))
            self.assertFalse(task_store._valid_reported_text('flagged-ascii', 64))
            self.assertTrue(task_store._valid_reported_text('plain-café', 64))
            self.assertFalse(task_store._valid_reported_text('flagged-café', 64))
            self.assertEqual(calls, ['plain-ascii', 'flagged-ascii', 'plain-café', 'flagged-café'])

            calls.clear()
            # Earlier failures must not invoke _emitted_sensitive
            self.assertFalse(task_store._valid_reported_text('bad\x00ascii', 64))
            self.assertFalse(task_store._valid_reported_text('   ', 64))
            self.assertFalse(task_store._valid_reported_text('too-long', 3))
            self.assertEqual(calls, [])

            self.assertTrue(task_store._scope_advice_text('plain-ascii', 64))
            self.assertFalse(task_store._scope_advice_text('flagged-ascii', 64))
            self.assertTrue(task_store._scope_advice_text('plain-café', 64))
            self.assertFalse(task_store._scope_advice_text('flagged-café', 64))
            self.assertEqual(calls, ['plain-ascii', 'flagged-ascii', 'plain-café', 'flagged-café'])

            calls.clear()
            self.assertFalse(task_store._scope_advice_text('bad\tascii', 64))
            self.assertFalse(task_store._scope_advice_text(' padded ', 64))
            self.assertFalse(task_store._scope_advice_text('too-long', 3))
            self.assertEqual(calls, [])
