"""#2793 (A13.4 section 4): a per-user routes file overrides the shipped default.

Every test runs with a temporary HOME, so no real per-user file is read.
"""

import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from llmtool import developer_routes
from llmtool.developer_routes import (
    RouteError, load_route_config, remote_test_timeout, role_timeout,
)
from llmtool.resource_locator import MAX_RESOURCE_BYTES

FILE_NAME = 'developer-routes.json'
SOURCE_FILE = Path(__file__).resolve().parents[1] / FILE_NAME
ROLE = 'codex-reviewer'
# (role timeout, remote test timeout) markers that tell the files apart.
USER = (4321, 1234)
EXPLICIT = (5432, 2345)
PACKAGED = (6543, 3456)


class _TempHomeCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        # patch.dict restores the whole environment, including the popped key.
        environ = mock.patch.dict(os.environ, {'HOME': str(self.home)})
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        self.config_dir = self.home / '.config' / 'llmtool'
        self.user_file = self.config_dir / FILE_NAME
        self.shipped = json.loads(SOURCE_FILE.read_text(encoding='utf-8'))

    def marked(self, markers):
        data = copy.deepcopy(self.shipped)
        data['roles'][ROLE]['timeout'], data['remote_test_timeout'] = markers
        return data

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def assert_loads(self, markers, path=None):
        config = load_route_config(path)
        self.assertEqual(
            (config['roles'][ROLE]['timeout'], config['remote_test_timeout']), markers)
        self.assertEqual(role_timeout(ROLE, path), markers[0])
        self.assertEqual(remote_test_timeout(path), markers[1])

    def assert_refused(self, code):
        calls = (('load_route_config', load_route_config),
                 ('role_timeout', lambda: role_timeout(ROLE)),
                 ('remote_test_timeout', remote_test_timeout))
        for name, call in calls:
            with self.subTest(call=name):
                with self.assertRaises(RouteError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)


class SourceDefaultTests(_TempHomeCase):
    def assert_source_default(self):
        expected = load_route_config(SOURCE_FILE)
        self.assertEqual(load_route_config(), expected)
        self.assertEqual(role_timeout(ROLE), role_timeout(ROLE, SOURCE_FILE))
        self.assertEqual(remote_test_timeout(), remote_test_timeout(SOURCE_FILE))

    def test_no_config_directory_uses_source_default(self):
        self.assertFalse(self.config_dir.exists())
        self.assert_source_default()

    def test_config_directory_without_file_uses_source_default(self):
        self.config_dir.mkdir(parents=True)
        self.assert_source_default()


class UserOverrideTests(_TempHomeCase):
    def test_valid_override_wins(self):
        self.write(self.user_file, self.marked(USER))
        self.assert_loads(USER)

    def test_absolute_xdg_config_home_selects_the_override(self):
        self.write(self.user_file, self.marked(PACKAGED))
        # user_config_paths.user_config_dir uses the llmtool subdirectory of
        # an absolute XDG_CONFIG_HOME value as the config directory.
        xdg = self.root / 'xdg'
        self.write(xdg / 'llmtool' / FILE_NAME, self.marked(USER))
        os.environ['XDG_CONFIG_HOME'] = str(xdg)
        self.assert_loads(USER)

    def test_symlink_override_refuses_without_fallback(self):
        target = self.write(self.root / 'target' / FILE_NAME, self.marked(USER))
        self.config_dir.mkdir(parents=True)
        self.user_file.symlink_to(target)
        self.assert_refused('ROUTE_CONFIG_UNAVAILABLE')

    def test_dangling_symlink_override_refuses_without_fallback(self):
        self.config_dir.mkdir(parents=True)
        self.user_file.symlink_to(self.root / 'absent.json')
        self.assert_refused('ROUTE_CONFIG_UNAVAILABLE')

    def test_symlink_config_directory_refuses_without_fallback(self):
        target = self.root / 'target'
        self.write(target / FILE_NAME, self.marked(USER))
        self.config_dir.parent.mkdir(parents=True)
        self.config_dir.symlink_to(target, target_is_directory=True)
        self.assert_refused('ROUTE_CONFIG_UNAVAILABLE')

    def test_oversize_override_refuses_without_fallback(self):
        self.write(self.user_file, self.marked(USER))
        # Trailing whitespace keeps the JSON valid: only the size is wrong.
        with self.user_file.open('ab') as stream:
            stream.write(b' ' * MAX_RESOURCE_BYTES)
        self.assertGreater(self.user_file.stat().st_size, MAX_RESOURCE_BYTES)
        self.assert_refused('ROUTE_CONFIG_UNAVAILABLE')

    def test_non_regular_override_refuses_without_fallback(self):
        self.user_file.mkdir(parents=True)
        self.assert_refused('ROUTE_CONFIG_UNAVAILABLE')

    def test_relative_xdg_config_home_refuses_without_fallback(self):
        os.environ['XDG_CONFIG_HOME'] = 'relative'
        self.assert_refused('ROUTE_CONFIG_UNAVAILABLE')

    def test_undeterminable_home_refuses_without_fallback(self):
        with mock.patch.object(Path, 'home', side_effect=RuntimeError):
            self.assert_refused('ROUTE_CONFIG_UNAVAILABLE')

    def test_override_with_invalid_content_keeps_the_validation_code(self):
        data = self.marked(USER)
        data['schema_version'] = 2
        self.write(self.user_file, data)
        self.assert_refused('ROUTE_CONFIG_INVALID')


class ExplicitPathTests(_TempHomeCase):
    def setUp(self):
        super().setUp()
        self.explicit = self.write(self.root / 'explicit' / FILE_NAME,
                                   self.marked(EXPLICIT))

    def test_explicit_path_ignores_valid_override_and_source_default(self):
        self.write(self.user_file, self.marked(USER))
        self.assert_loads(EXPLICIT, self.explicit)

    def test_explicit_path_ignores_invalid_override(self):
        self.user_file.mkdir(parents=True)
        self.assert_loads(EXPLICIT, self.explicit)

    def test_missing_explicit_path_keeps_invalid_code(self):
        self.write(self.user_file, self.marked(USER))
        with self.assertRaises(RouteError) as caught:
            load_route_config(self.root / 'absent.json')
        self.assertEqual(caught.exception.code, 'ROUTE_CONFIG_INVALID')


class InstalledLayoutTests(_TempHomeCase):
    """The loader's module path is moved into a temporary installed layout."""

    def setUp(self):
        super().setUp()
        self.site = self.root / 'site-packages'
        package = self.site / 'llmtool'
        module = package / 'developer_routes' / '__init__.py'
        module.parent.mkdir(parents=True)
        self.package_file = package / FILE_NAME
        self.source_file = self.site / FILE_NAME
        moved = mock.patch.object(developer_routes, '__file__', str(module))
        moved.start()
        self.addCleanup(moved.stop)

    def test_package_data_file_is_the_default(self):
        self.write(self.package_file, self.marked(PACKAGED))
        self.assert_loads(PACKAGED)

    def test_override_wins_over_package_data_file(self):
        self.write(self.package_file, self.marked(PACKAGED))
        self.write(self.user_file, self.marked(USER))
        self.assert_loads(USER)

    def test_no_shipped_file_refuses(self):
        self.assert_refused('ROUTE_CONFIG_UNAVAILABLE')

    def test_differing_shipped_files_refuse(self):
        self.write(self.source_file, self.marked(EXPLICIT))
        self.write(self.package_file, self.marked(PACKAGED))
        self.assert_refused('ROUTE_CONFIG_UNAVAILABLE')


if __name__ == '__main__':
    unittest.main()
