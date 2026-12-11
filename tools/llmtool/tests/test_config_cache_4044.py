"""The config parse cache must not answer a same-identity file rewrite (#4044)."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from llmtool import config
from llmtool.errors import LLMToolError


class ConfigCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "config.yaml"
        config._YAML_CACHE.clear()
        self.addCleanup(config._YAML_CACHE.clear)

    def read(self):
        return config._read_yaml(self.path, "user config")

    def write(self, text):
        self.path.write_text(text, encoding="utf-8")

    def test_rewrite_with_the_same_recorded_identity_returns_new_content(self):
        self.write("generation: {max_tokens: 100}\n")
        held_identity = config._file_identity(self.path.stat())
        with patch.object(config, "_file_identity", return_value=held_identity):
            self.assertEqual(self.read(), {"generation": {"max_tokens": 100}})
            # Same size, and the recorded identity is held equal across the write.
            self.write("generation: {max_tokens: 200}\n")
            self.assertEqual(self.read(), {"generation": {"max_tokens": 200}})

    def test_unchanged_file_is_parsed_once_per_process(self):
        self.write("generation: {max_tokens: 100}\n")
        with patch.object(yaml, "load", wraps=yaml.load) as load:
            self.assertEqual(self.read(), {"generation": {"max_tokens": 100}})
            self.assertEqual(self.read(), {"generation": {"max_tokens": 100}})
        self.assertEqual(load.call_count, 1)

    def test_malformed_file_raises_on_every_call_and_is_not_cached(self):
        self.write("generation: [unterminated\n")
        for _ in range(2):
            with self.assertRaisesRegex(LLMToolError, "malformed YAML"):
                self.read()
            self.assertEqual(config._YAML_CACHE, {})


if __name__ == "__main__":
    unittest.main()
