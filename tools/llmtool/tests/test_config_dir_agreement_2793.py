"""Tests for llmtool.config_dir_agreement: pure config directory comparison.

Every input is synthetic; no real home path or filesystem entry is read.
The tests call config.user_config_path to obtain the configuration file path.
"""

import os
from pathlib import Path
import unittest
from unittest import mock

from llmtool import config
from llmtool.config_dir_agreement import (
    AGREE,
    XDG_INVALID,
    config_dir_agreement,
)

HOME = '/base/user-one'
DEFAULT_CONFIG_PATH = Path(HOME) / '.config/llmtool/config.yaml'


def _user_config_path(env):
    with mock.patch.dict(os.environ, env, clear=True):
        return config.user_config_path(HOME)


class ConfigDirAgreementTest(unittest.TestCase):
    def test_unset_xdg_config_home_agrees(self):
        env = {}
        self.assertEqual(
            config_dir_agreement(_user_config_path(env), env, HOME),
            AGREE)

    def test_xdg_config_home_at_dot_config_under_home_agrees(self):
        env = {'XDG_CONFIG_HOME': HOME + '/.config'}
        self.assertEqual(
            config_dir_agreement(_user_config_path(env), env, HOME),
            AGREE)

    def test_xdg_config_home_at_another_absolute_directory_agrees(self):
        env = {'XDG_CONFIG_HOME': '/srv/llmtool-cfg'}
        self.assertEqual(
            config_dir_agreement(_user_config_path(env), env, HOME),
            AGREE)

    def test_matching_absolute_xdg_config_home_agrees(self):
        env = {'XDG_CONFIG_HOME': HOME + '/.config/llmtool'}
        self.assertEqual(
            config_dir_agreement(_user_config_path(env), env, HOME),
            AGREE)

    def test_relative_xdg_config_home_is_invalid(self):
        env = {'XDG_CONFIG_HOME': 'cfg/llmtool'}
        self.assertEqual(
            config_dir_agreement(DEFAULT_CONFIG_PATH, env, HOME),
            XDG_INVALID)

    def test_empty_xdg_config_home_is_invalid(self):
        env = {'XDG_CONFIG_HOME': ''}
        self.assertEqual(
            config_dir_agreement(DEFAULT_CONFIG_PATH, env, HOME),
            XDG_INVALID)


if __name__ == '__main__':
    unittest.main()
