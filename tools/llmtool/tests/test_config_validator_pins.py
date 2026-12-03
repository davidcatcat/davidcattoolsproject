"""Direct unit tests pinning config.py validators for issue #3394."""

import unittest
from pathlib import Path

from llmtool.config import (
    CODEX_DIRECT_MAX_TIMEOUT_SECONDS,
    _validate_pm_runtime,
    validate_codex_direct_timeout,
    validate_pm_claude_config_dir,
)
from llmtool.errors import LLMToolError


_EXPECTED_TIMEOUT_ERROR = (
    "codex_direct.timeout_seconds must be an integer from 1 through %d"
    % CODEX_DIRECT_MAX_TIMEOUT_SECONDS
)
_EXPECTED_CONFIG_DIR_ERROR = "pm_runtime.claude_config_dir must be an absolute path"
_EXPECTED_PM_RUNTIME_FIELD_ERROR = "user pm_runtime: forbidden or unsupported field"


class CodexDirectTimeoutValidatorTests(unittest.TestCase):
    def _assert_rejected(self, value, *, check_value_absent=True):
        with self.assertRaises(LLMToolError) as caught:
            validate_codex_direct_timeout(value)
        message = str(caught.exception)
        self.assertEqual(message, _EXPECTED_TIMEOUT_ERROR)
        if check_value_absent:
            self.assertNotIn(str(value), message)

    def test_codex_direct_timeout_rejects_zero(self):
        # "0" appears in the fixed maximum text, so exact message equality
        # verifies the offending value is not interpolated.
        self._assert_rejected(0, check_value_absent=False)

    def test_codex_direct_timeout_accepts_one(self):
        result = validate_codex_direct_timeout(1)
        self.assertEqual(result, 1)
        self.assertIs(type(result), int)

    def test_codex_direct_timeout_accepts_module_maximum(self):
        result = validate_codex_direct_timeout(CODEX_DIRECT_MAX_TIMEOUT_SECONDS)
        self.assertEqual(result, CODEX_DIRECT_MAX_TIMEOUT_SECONDS)
        self.assertIs(type(result), int)

    def test_codex_direct_timeout_rejects_above_maximum(self):
        self._assert_rejected(CODEX_DIRECT_MAX_TIMEOUT_SECONDS + 1)

    def test_codex_direct_timeout_rejects_negative(self):
        self._assert_rejected(-10)

    def test_codex_direct_timeout_rejects_bool(self):
        for value in (True, False):
            with self.subTest(value=value):
                self._assert_rejected(value)

    def test_codex_direct_timeout_rejects_float(self):
        for value in (1.5, float(CODEX_DIRECT_MAX_TIMEOUT_SECONDS)):
            with self.subTest(value=value):
                self._assert_rejected(value)

    def test_codex_direct_timeout_rejects_str(self):
        for value in ("60", "not-an-int"):
            with self.subTest(value=value):
                self._assert_rejected(value)

    def test_codex_direct_timeout_rejects_none(self):
        self._assert_rejected(None)


class PmClaudeConfigDirValidatorTests(unittest.TestCase):
    def _assert_rejected(self, value, *, check_value_absent=True):
        with self.assertRaises(LLMToolError) as caught:
            validate_pm_claude_config_dir(value)
        message = str(caught.exception)
        self.assertEqual(message, _EXPECTED_CONFIG_DIR_ERROR)
        if check_value_absent:
            self.assertNotIn(str(value), message)

    def test_pm_claude_config_dir_rejects_non_str(self):
        for value in (123, None, True, Path("/synthetic/pm/claude")):
            with self.subTest(value=value):
                self._assert_rejected(value)

    def test_pm_claude_config_dir_rejects_empty_string(self):
        self._assert_rejected("", check_value_absent=False)

    def test_pm_claude_config_dir_rejects_relative_path(self):
        self._assert_rejected("relative/synthetic/claude")

    def test_pm_claude_config_dir_accepts_length_1024(self):
        path = "/" + "a" * 1023
        self.assertEqual(len(path), 1024)
        result = validate_pm_claude_config_dir(path)
        self.assertEqual(result, path)
        self.assertIs(result, path)

    def test_pm_claude_config_dir_rejects_length_1025(self):
        path = "/" + "a" * 1024
        self.assertEqual(len(path), 1025)
        self._assert_rejected(path)

    def test_pm_claude_config_dir_rejects_c0_nul(self):
        self._assert_rejected("/synthetic/claude\x00dir")

    def test_pm_claude_config_dir_rejects_c0_whitespace(self):
        for char in ("\t", "\n", "\x0b", "\x0c", "\r"):
            with self.subTest(codepoint=hex(ord(char))):
                self._assert_rejected(f"/synthetic/claude{char}dir")

    def test_pm_claude_config_dir_rejects_c0_other(self):
        whitespace_c0 = {0x09, 0x0A, 0x0B, 0x0C, 0x0D}
        for codepoint in range(0x01, 0x20):
            if codepoint in whitespace_c0:
                continue
            with self.subTest(codepoint=hex(codepoint)):
                self._assert_rejected(f"/synthetic/claude{chr(codepoint)}dir")

    def test_pm_claude_config_dir_rejects_del(self):
        self._assert_rejected("/synthetic/claude\x7fdir")

    def test_pm_claude_config_dir_accepts_valid_absolute_path(self):
        path = "/synthetic/pm/claude-account"
        result = validate_pm_claude_config_dir(path)
        self.assertEqual(result, path)
        self.assertIs(result, path)


class PmRuntimeValidatorTests(unittest.TestCase):
    def test_pm_runtime_rejects_unknown_field(self):
        with self.assertRaises(LLMToolError) as caught:
            _validate_pm_runtime({
                "claude_config_dir": "/synthetic/pm/claude-account",
                "unexpected_field": "bad-value",
            })
        message = str(caught.exception)
        self.assertEqual(message, _EXPECTED_PM_RUNTIME_FIELD_ERROR)
        self.assertNotIn("unexpected_field", message)
        self.assertNotIn("bad-value", message)

    def test_pm_runtime_accepts_valid_fragment(self):
        for fragment in (
            {"claude_config_dir": "/synthetic/pm/claude-account"},
            {},
        ):
            with self.subTest(fragment=fragment):
                self.assertIsNone(_validate_pm_runtime(fragment))
