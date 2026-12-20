"""Tests for config.user_config_path following user_config_paths.user_config_dir.

Every input is synthetic; no real home path or filesystem entry is read.
"""

import os
from pathlib import Path
import unittest
from unittest import mock

from llmtool import config
from llmtool.config_dir_agreement import AGREE, config_dir_agreement
from llmtool.errors import LLMToolError
from llmtool.user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
)

HOME = '/base/user-one'


class UserConfigPathTest(unittest.TestCase):
    def _path(self, env, home=HOME):
        with mock.patch.dict(os.environ, env, clear=True):
            return config.user_config_path(home)

    def test_unset_xdg_config_home_gives_the_old_path(self):
        self.assertEqual(
            self._path({}),
            Path(HOME) / '.config/llmtool/config.yaml')

    def test_absolute_xdg_config_home_places_config_yaml_inside_its_llmtool_subdirectory(self):
        self.assertEqual(
            self._path({XDG_CONFIG_HOME_ENV: '/srv/llmtool-cfg'}),
            Path('/srv/llmtool-cfg/llmtool/config.yaml'))

    def test_relative_or_empty_xdg_config_home_refuses_with_fixed_code(self):
        for raw in ('cfg/llmtool', ''):
            with self.subTest(raw=raw):
                with self.assertRaises(LLMToolError) as caught:
                    self._path({XDG_CONFIG_HOME_ENV: raw})
                self.assertEqual(
                    caught.exception.code, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)

    def test_config_dir_agreement_agrees_for_readable_cases(self):
        cases = (
            {},
            {XDG_CONFIG_HOME_ENV: HOME + '/.config'},
            {XDG_CONFIG_HOME_ENV: HOME + '/.config/llmtool'},
            {XDG_CONFIG_HOME_ENV: '/srv/llmtool-cfg'},
        )
        for env in cases:
            with self.subTest(env=env):
                path = self._path(env)
                self.assertEqual(config_dir_agreement(path, env, HOME), AGREE)


if __name__ == '__main__':
    unittest.main()
