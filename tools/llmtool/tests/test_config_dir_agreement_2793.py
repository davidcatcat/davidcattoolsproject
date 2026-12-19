"""Tests for llmtool.config_dir_agreement: pure config directory comparison.

Every input is synthetic; no real home path or filesystem entry is read.
The tests call config.user_config_path to obtain the configuration file path.
"""

import unittest

from llmtool import config
from llmtool.config_dir_agreement import (
    AGREE,
    DIFFER,
    XDG_INVALID,
    config_dir_agreement,
)

HOME = '/base/user-one'


class ConfigDirAgreementTest(unittest.TestCase):
    def test_unset_xdg_config_home_agrees(self):
        self.assertEqual(
            config_dir_agreement(config.user_config_path(HOME), {}, HOME),
            AGREE)

    def test_xdg_config_home_at_dot_config_under_home_differs(self):
        env = {'XDG_CONFIG_HOME': HOME + '/.config'}
        self.assertEqual(
            config_dir_agreement(config.user_config_path(HOME), env, HOME),
            DIFFER)

    def test_xdg_config_home_at_another_absolute_directory_differs(self):
        env = {'XDG_CONFIG_HOME': '/srv/llmtool-cfg'}
        self.assertEqual(
            config_dir_agreement(config.user_config_path(HOME), env, HOME),
            DIFFER)

    def test_matching_absolute_xdg_config_home_agrees(self):
        env = {'XDG_CONFIG_HOME': HOME + '/.config/llmtool'}
        self.assertEqual(
            config_dir_agreement(config.user_config_path(HOME), env, HOME),
            AGREE)

    def test_relative_xdg_config_home_is_invalid(self):
        env = {'XDG_CONFIG_HOME': 'cfg/llmtool'}
        self.assertEqual(
            config_dir_agreement(config.user_config_path(HOME), env, HOME),
            XDG_INVALID)

    def test_empty_xdg_config_home_is_invalid(self):
        env = {'XDG_CONFIG_HOME': ''}
        self.assertEqual(
            config_dir_agreement(config.user_config_path(HOME), env, HOME),
            XDG_INVALID)


if __name__ == '__main__':
    unittest.main()
