"""Tests for llmtool.user_config_paths: pure per-user config dir resolution.

Every input is a synthetic value; the process environment, any real home
path and the filesystem are never read for inputs. Refusal-flow cases
exercise the fixed-code exception that the pure function raises and still
check the real behaviour.
"""

import os
import unittest

from llmtool.user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
    UserConfigDirError,
    user_config_dir,
)

HOME_A = '/base/user-one'
HOME_B = '/base/user-two'


class FixedCodeTest(unittest.TestCase):
    def test_code_is_a_fixed_nonempty_string(self):
        self.assertIsInstance(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE, str)
        self.assertTrue(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)

    def test_error_is_a_value_error_carrying_the_code(self):
        error = UserConfigDirError(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)
        self.assertIsInstance(error, ValueError)
        self.assertEqual(error.code, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)
        self.assertEqual(str(error), CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)


class AbsoluteXdgValueTest(unittest.TestCase):
    def test_absolute_xdg_value_gets_the_llmtool_subdirectory(self):
        self.assertEqual(
            user_config_dir({XDG_CONFIG_HOME_ENV: '/srv/llmtool-cfg'}, HOME_A),
            '/srv/llmtool-cfg/llmtool')

    def test_absolute_xdg_value_with_trailing_slash_gets_the_llmtool_subdirectory(self):
        self.assertEqual(
            user_config_dir({XDG_CONFIG_HOME_ENV: '/srv/llmtool-cfg/'},
                             HOME_A),
            '/srv/llmtool-cfg/llmtool')

    def test_absolute_xdg_value_is_used_regardless_of_home(self):
        self.assertEqual(
            user_config_dir({XDG_CONFIG_HOME_ENV: '/srv/llmtool-cfg'}, HOME_B),
            '/srv/llmtool-cfg/llmtool')


class UnsetXdgValueTest(unittest.TestCase):
    def test_empty_mapping_falls_back_to_config_llmtool_under_home(self):
        self.assertEqual(
            user_config_dir({}, HOME_A),
            HOME_A + '/.config/llmtool')

    def test_mapping_without_the_key_falls_back_to_config_llmtool(self):
        env = {'OTHER': 'value'}
        self.assertEqual(
            user_config_dir(env, HOME_A),
            HOME_A + '/.config/llmtool')

    def test_fallback_uses_the_home_path_as_given(self):
        self.assertEqual(
            user_config_dir({}, 'relative/base'),
            'relative/base/.config/llmtool')

    def test_home_trailing_slash_does_not_duplicate_separator(self):
        self.assertEqual(
            user_config_dir({}, HOME_A + '/'),
            HOME_A + '/.config/llmtool')


class RefusalTest(unittest.TestCase):
    def assertRefused(self, raw):
        with self.assertRaises(UserConfigDirError) as caught:
            user_config_dir({XDG_CONFIG_HOME_ENV: raw}, HOME_A)
        self.assertEqual(caught.exception.code,
                         CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)

    def test_relative_xdg_value_is_refused_with_the_fixed_code(self):
        self.assertRefused('cfg/llmtool')

    def test_dot_prefixed_xdg_value_is_refused_with_the_fixed_code(self):
        self.assertRefused('./cfg/llmtool')

    def test_tilde_prefixed_xdg_value_is_refused_with_the_fixed_code(self):
        self.assertRefused('~/cfg/llmtool')

    def test_single_component_xdg_value_is_refused_with_the_fixed_code(self):
        self.assertRefused('llmtool')

    def test_empty_xdg_value_is_refused_with_the_fixed_code(self):
        self.assertRefused('')


class NoSideInputTest(unittest.TestCase):
    def test_process_environment_is_not_consulted(self):
        old = os.environ.get(XDG_CONFIG_HOME_ENV)
        os.environ[XDG_CONFIG_HOME_ENV] = '/should/not/leak'
        try:
            self.assertEqual(
                user_config_dir({}, HOME_A),
                HOME_A + '/.config/llmtool')
        finally:
            if old is None:
                del os.environ[XDG_CONFIG_HOME_ENV]
            else:
                os.environ[XDG_CONFIG_HOME_ENV] = old

    def test_explicit_mapping_wins_over_any_other_source(self):
        env = {XDG_CONFIG_HOME_ENV: '/srv/llmtool-cfg'}
        self.assertEqual(user_config_dir(env, HOME_A), '/srv/llmtool-cfg/llmtool')


if __name__ == '__main__':
    unittest.main()
