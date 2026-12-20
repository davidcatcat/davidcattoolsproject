"""Tests for llmtool.config_override (A13.4 per-user override resolution)."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from llmtool.config_override import (
    ConfigOverrideError,
    DEFAULT_MISSING_CODE,
    INVALID_ENV_CODE,
    SHIPPED_DEFAULT,
    USER_OVERRIDE,
    USER_OVERRIDE_INVALID_CODE,
    resolve_config_resource,
)
from llmtool.resource_locator import AMBIGUOUS_RESOURCE_CODE, ResourceLocatorError
from llmtool.user_config_paths import CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE


class ConfigOverrideTest(unittest.TestCase):
    RESOURCE = 'developer-routes.json'

    def _assert_no_leaks(self, exc, *sensitive_substrings):
        message = str(exc)
        for item in sensitive_substrings:
            if item:
                self.assertNotIn(item, message)

    def test_user_override_wins_over_shipped_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            user_dir = home / '.config' / 'llmtool'
            user_dir.mkdir(parents=True)
            override = user_dir / self.RESOURCE
            override.write_text('{"synthetic": "user-override"}\n', encoding='utf-8')

            shipped_a = root / 'shipped_a'
            shipped_b = root / 'shipped_b'
            shipped_a.mkdir()
            shipped_b.mkdir()
            (shipped_a / self.RESOURCE).write_text('{"synthetic": "default-a"}\n', encoding='utf-8')
            (shipped_b / self.RESOURCE).write_text('{"synthetic": "default-b"}\n', encoding='utf-8')

            chosen, source = resolve_config_resource(
                {},
                home,
                self.RESOURCE,
                (shipped_a, shipped_b),
            )
            self.assertEqual(chosen, override)
            self.assertEqual(source, USER_OVERRIDE)

    def test_xdg_config_home_override_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            xdg_dir = root / 'custom-xdg'
            xdg_dir.mkdir()
            override_dir = xdg_dir / 'llmtool'
            override_dir.mkdir()
            override = override_dir / self.RESOURCE
            override.write_text('{"synthetic": "xdg-override"}\n', encoding='utf-8')

            shipped = root / 'shipped'
            shipped.mkdir()
            (shipped / self.RESOURCE).write_text('{"synthetic": "default"}\n', encoding='utf-8')

            chosen, source = resolve_config_resource(
                {'XDG_CONFIG_HOME': str(xdg_dir)},
                home,
                self.RESOURCE,
                (shipped,),
            )
            self.assertEqual(chosen, override)
            self.assertEqual(source, USER_OVERRIDE)

    def test_no_override_falls_back_to_shipped_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()

            missing_dir = root / 'missing'
            shipped = root / 'shipped'
            shipped.mkdir()
            default_file = shipped / self.RESOURCE
            default_file.write_text('{"synthetic": "default"}\n', encoding='utf-8')

            chosen, source = resolve_config_resource(
                {},
                home,
                self.RESOURCE,
                (missing_dir, shipped),
            )
            self.assertEqual(chosen, default_file)
            self.assertEqual(source, SHIPPED_DEFAULT)

    def test_symlink_override_refuses_without_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            user_dir = home / '.config' / 'llmtool'
            user_dir.mkdir(parents=True)

            target = root / 'symlink-target-sentinel.json'
            target.write_text('{"synthetic": "target-value-sentinel"}\n', encoding='utf-8')
            override = user_dir / self.RESOURCE
            try:
                os.symlink(target, override)
            except (OSError, NotImplementedError):
                self.skipTest('symlinks not supported in this environment')

            shipped = root / 'shipped'
            shipped.mkdir()
            (shipped / self.RESOURCE).write_text('{"synthetic": "default"}\n', encoding='utf-8')

            with self.assertRaises(ConfigOverrideError) as caught:
                resolve_config_resource({}, home, self.RESOURCE, (shipped,))
            self.assertEqual(caught.exception.code, USER_OVERRIDE_INVALID_CODE)
            self._assert_no_leaks(
                caught.exception,
                str(root),
                str(override),
                str(target),
                'target-value-sentinel',
                self.RESOURCE,
            )

    def test_directory_override_refuses_without_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            user_dir = home / '.config' / 'llmtool'
            (user_dir / self.RESOURCE).mkdir(parents=True)

            shipped = root / 'shipped'
            shipped.mkdir()
            (shipped / self.RESOURCE).write_text('{"synthetic": "default"}\n', encoding='utf-8')

            with self.assertRaises(ConfigOverrideError) as caught:
                resolve_config_resource({}, home, self.RESOURCE, (shipped,))
            self.assertEqual(caught.exception.code, USER_OVERRIDE_INVALID_CODE)
            self._assert_no_leaks(caught.exception, str(root), self.RESOURCE)

    def test_symlink_user_config_dir_refuses_without_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            (home / '.config').mkdir(parents=True)
            real_dir = root / 'real-config-dir-sentinel'
            real_dir.mkdir()
            try:
                os.symlink(real_dir, home / '.config' / 'llmtool')
            except (OSError, NotImplementedError):
                self.skipTest('symlinks not supported in this environment')

            shipped = root / 'shipped'
            shipped.mkdir()
            (shipped / self.RESOURCE).write_text('{"synthetic": "default"}\n', encoding='utf-8')

            with self.assertRaises(ConfigOverrideError) as caught:
                resolve_config_resource({}, home, self.RESOURCE, (shipped,))
            self.assertEqual(caught.exception.code, USER_OVERRIDE_INVALID_CODE)
            self._assert_no_leaks(caught.exception, str(root), 'real-config-dir-sentinel')

    def test_oversize_override_refuses_without_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            user_dir = home / '.config' / 'llmtool'
            user_dir.mkdir(parents=True)
            override = user_dir / self.RESOURCE
            override.write_text('oversize-value-sentinel', encoding='utf-8')

            shipped = root / 'shipped'
            shipped.mkdir()
            (shipped / self.RESOURCE).write_text('ok', encoding='utf-8')

            with self.assertRaises(ConfigOverrideError) as caught:
                resolve_config_resource(
                    {},
                    home,
                    self.RESOURCE,
                    (shipped,),
                    max_bytes=8,
                )
            self.assertEqual(caught.exception.code, USER_OVERRIDE_INVALID_CODE)
            self._assert_no_leaks(
                caught.exception,
                str(root),
                str(override),
                'oversize-value-sentinel',
            )

    def test_two_differing_shipped_defaults_refused_as_ambiguous(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()

            shipped_a = root / 'shipped-a-sentinel'
            shipped_b = root / 'shipped-b-sentinel'
            shipped_a.mkdir()
            shipped_b.mkdir()
            (shipped_a / self.RESOURCE).write_text('{"synthetic": "value-a-sentinel"}\n', encoding='utf-8')
            (shipped_b / self.RESOURCE).write_text('{"synthetic": "value-b-sentinel"}\n', encoding='utf-8')

            with self.assertRaises(ResourceLocatorError) as caught:
                resolve_config_resource({}, home, self.RESOURCE, (shipped_a, shipped_b))
            self.assertEqual(caught.exception.code, AMBIGUOUS_RESOURCE_CODE)
            self._assert_no_leaks(
                caught.exception,
                str(root),
                'shipped-a-sentinel',
                'shipped-b-sentinel',
                'value-a-sentinel',
                'value-b-sentinel',
                self.RESOURCE,
            )

    def test_missing_override_and_missing_defaults_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            shipped = root / 'shipped-missing-sentinel'
            shipped.mkdir()

            with self.assertRaises(ResourceLocatorError) as caught:
                resolve_config_resource({}, home, self.RESOURCE, (shipped,))
            self.assertEqual(caught.exception.code, DEFAULT_MISSING_CODE)
            self._assert_no_leaks(
                caught.exception,
                str(root),
                'shipped-missing-sentinel',
                self.RESOURCE,
            )

    def test_invalid_environment_refuses_without_leaking_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            shipped = root / 'shipped'
            shipped.mkdir()
            (shipped / self.RESOURCE).write_text('{"synthetic": "default"}\n', encoding='utf-8')

            for bad_env, expected_code, sentinel in (
                ({'XDG_CONFIG_HOME': 'relative/xdg-sentinel'}, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE, 'xdg-sentinel'),
                ({'XDG_CONFIG_HOME': ''}, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE, ''),
                ({'XDG_CONFIG_HOME': 12345}, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE, '12345'),
                (None, INVALID_ENV_CODE, ''),
            ):
                with self.subTest(bad_env=bad_env):
                    with self.assertRaises(ConfigOverrideError) as caught:
                        resolve_config_resource(bad_env, home, self.RESOURCE, (shipped,))
                    self.assertEqual(caught.exception.code, expected_code)
                    self._assert_no_leaks(caught.exception, str(root), sentinel)

            with self.assertRaises(ConfigOverrideError) as caught:
                resolve_config_resource({}, 'relative/home-sentinel', self.RESOURCE, (shipped,))
            self.assertEqual(caught.exception.code, INVALID_ENV_CODE)
            self._assert_no_leaks(caught.exception, 'home-sentinel')

    def test_invalid_resource_name_refuses_without_leaking_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            shipped = root / 'shipped'
            shipped.mkdir()

            for bad_name in ('../escape-sentinel', 'sub/file-sentinel', ''):
                with self.subTest(bad_name=bad_name):
                    with self.assertRaises(ConfigOverrideError) as caught:
                        resolve_config_resource({}, home, bad_name, (shipped,))
                    self.assertEqual(caught.exception.code, DEFAULT_MISSING_CODE)
                    self._assert_no_leaks(caught.exception, bad_name, 'escape-sentinel', 'file-sentinel')


if __name__ == '__main__':
    unittest.main()
