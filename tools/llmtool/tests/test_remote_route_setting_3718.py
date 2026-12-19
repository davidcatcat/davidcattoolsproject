"""#3718 R-4: read the Claude Developer route setting.

No SSH, no network and no host access: the reader only reads one local file,
and every file these tests create lives in a temporary directory.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import remote_route_setting as rrs

_NO_BLOCK_SECONDS = 5


def _host_entry(**overrides):
    entry = {
        'host': 'build-host.example',
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': '/usr/local/bin/claude',
        'config_dirs': {
            'acct-alpha': '/srv/claude/alpha',
            'acct-beta': '/srv/claude/beta',
        },
    }
    entry.update(overrides)
    return entry


class _TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.path = self.root / 'route-setting.json'

    def write_json(self, value):
        self.path.write_text(json.dumps(value), encoding='utf-8')
        return self.path

    def write_raw(self, raw: bytes):
        self.path.write_bytes(raw)
        return self.path

    def assertRefused(self, result, code):
        self.assertEqual(result, {'ok': False, 'code': code, 'route': None, 'host_entry': None})
        self.assertIn(code, rrs.REFUSAL_CODES)
        self.assertNotEqual(result['route'], rrs.ROUTE_MAC)

    def read_without_blocking(self, path):
        box = {}

        def target():
            box['result'] = rrs.read_legacy_route_setting(path)

        worker = threading.Thread(target=target, daemon=True)
        worker.start()
        worker.join(_NO_BLOCK_SECONDS)
        self.assertFalse(worker.is_alive(), 'reader blocked on a non-regular path')
        return box['result']


class MacDefaultTest(_TempDirCase):
    def test_absent_setting_reports_mac(self):
        result = rrs.read_legacy_route_setting(self.path)
        self.assertEqual(result, {
            'ok': True, 'code': rrs.ROUTE_SETTING_MAC, 'route': rrs.ROUTE_MAC, 'host_entry': None,
        })

    def test_absent_setting_as_str_path_reports_mac(self):
        result = rrs.read_legacy_route_setting(str(self.path))
        self.assertEqual(result['code'], rrs.ROUTE_SETTING_MAC)

    def test_absent_parent_directory_reports_mac(self):
        result = rrs.read_legacy_route_setting(self.root / 'missing' / 'route-setting.json')
        self.assertEqual(result['code'], rrs.ROUTE_SETTING_MAC)

    def test_explicit_mac_selection_reports_mac(self):
        result = rrs.read_legacy_route_setting(self.write_json({'route': 'mac'}))
        self.assertEqual(result, {
            'ok': True, 'code': rrs.ROUTE_SETTING_MAC, 'route': rrs.ROUTE_MAC, 'host_entry': None,
        })

    def test_reader_writes_nothing(self):
        self.write_json({'route': 'mac'})
        before = sorted(p.name for p in self.root.iterdir())
        rrs.read_legacy_route_setting(self.path)
        rrs.read_legacy_route_setting(self.root / 'absent.json')
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), before)


class RemoteSelectionTest(_TempDirCase):
    def test_valid_host_entry_is_returned(self):
        entry = _host_entry()
        result = rrs.read_legacy_route_setting(self.write_json({'route': 'remote', 'host_entry': entry}))
        self.assertTrue(result['ok'])
        self.assertEqual(result['code'], rrs.ROUTE_SETTING_REMOTE)
        self.assertEqual(result['route'], rrs.ROUTE_REMOTE)
        self.assertEqual(result['host_entry'], entry)

    def test_returned_entry_passes_the_merged_remote_run_check(self):
        result = rrs.read_legacy_route_setting(self.write_json({'route': 'remote', 'host_entry': _host_entry()}))
        validated = rdr._validate_host_entry(result['host_entry'])
        self.assertEqual(validated['host'], 'build-host.example')

    def test_optional_keys_the_remote_run_accepts_are_kept(self):
        entry = _host_entry(base='/var/tmp', port=None)
        result = rrs.read_legacy_route_setting(self.write_json({'route': 'remote', 'host_entry': entry}))
        self.assertEqual(result['code'], rrs.ROUTE_SETTING_REMOTE)
        self.assertEqual(result['host_entry'], entry)
        rdr._validate_host_entry(result['host_entry'])

    def test_returned_entry_is_a_fresh_copy(self):
        self.write_json({'route': 'remote', 'host_entry': _host_entry()})
        first = rrs.read_legacy_route_setting(self.path)
        first['host_entry']['config_dirs']['acct-gamma'] = '/srv/claude/gamma'
        second = rrs.read_legacy_route_setting(self.path)
        self.assertNotIn('acct-gamma', second['host_entry']['config_dirs'])


class MalformedSettingTest(_TempDirCase):
    def test_mac_with_extra_key_is_refused(self):
        for extra in ({'host_entry': _host_entry()}, {'note': 'x'}, {'host_entry': None}):
            with self.subTest(extra=sorted(extra)):
                result = rrs.read_legacy_route_setting(self.write_json({'route': 'mac', **extra}))
                self.assertRefused(result, rrs.ROUTE_SETTING_SHAPE_INVALID)

    def test_remote_with_extra_or_missing_key_is_refused(self):
        for setting in (
                {'route': 'remote'},
                {'route': 'remote', 'host_entry': _host_entry(), 'extra': 1},
                {'route': 'remote', 'host': 'build-host.example'},
        ):
            with self.subTest(setting=sorted(setting)):
                result = rrs.read_legacy_route_setting(self.write_json(setting))
                self.assertRefused(result, rrs.ROUTE_SETTING_SHAPE_INVALID)

    def test_unknown_or_mistyped_route_is_refused(self):
        for setting in (
                {},
                {'route': 'Mac'},
                {'route': 'ec2'},
                {'route': None},
                {'route': ['mac']},
                {'route': 1},
                {'host_entry': _host_entry()},
        ):
            with self.subTest(setting=setting):
                result = rrs.read_legacy_route_setting(self.write_json(setting))
                self.assertRefused(result, rrs.ROUTE_SETTING_SHAPE_INVALID)

    def test_non_object_top_level_is_refused(self):
        for value in ('mac', ['mac'], None, 1, True):
            with self.subTest(value=value):
                result = rrs.read_legacy_route_setting(self.write_json(value))
                self.assertRefused(result, rrs.ROUTE_SETTING_SHAPE_INVALID)

    def test_invalid_host_entry_is_refused(self):
        for bad in (
                _host_entry(host='-bad-host'),
                _host_entry(user='root'),
                _host_entry(repo_path='relative/repo'),
                _host_entry(executable='claude'),
                _host_entry(config_dirs={}),
                _host_entry(config_dirs={'acct-alpha': 'relative/cfg'}),
                _host_entry(port=2222),
                _host_entry(base='relative'),
                _host_entry(extra_key='unexpected'),
                {key: value for key, value in _host_entry().items() if key != 'host'},
                'build-host.example',
                ['build-host.example'],
                None,
        ):
            with self.subTest(bad=bad):
                result = rrs.read_legacy_route_setting(self.write_json({'route': 'remote', 'host_entry': bad}))
                self.assertRefused(result, rrs.ROUTE_SETTING_HOST_ENTRY_INVALID)

    def test_invalid_json_is_refused(self):
        for raw in (
                b'',
                b'   ',
                b'{"route": "mac"',
                b'{"route": "mac"} trailing',
                b'{"route": "mac", "route": "mac"}',
                b'{"route": "remote", "host_entry": {"port": NaN}}',
                b'\xff\xfe',
                # Deep nesting within the size bound.
                b'[' * 30000 + b']' * 30000,
        ):
            with self.subTest(raw=raw[:40]):
                result = rrs.read_legacy_route_setting(self.write_raw(raw))
                self.assertRefused(result, rrs.ROUTE_SETTING_JSON_INVALID)

    def test_nesting_past_the_depth_bound_is_json_invalid(self):
        depth = rrs.MAX_JSON_DEPTH + 1
        for raw in (
                b'[' * depth + b']' * depth,
                b'{"route": ' + b'[' * depth + b']' * depth + b'}',
                # Unbalanced deep nesting is refused by the bound, not parsed.
                b'{' * depth,
        ):
            with self.subTest(raw=raw[:40]):
                result = rrs.read_legacy_route_setting(self.write_raw(raw))
                self.assertRefused(result, rrs.ROUTE_SETTING_JSON_INVALID)

    def test_nesting_at_the_depth_bound_reaches_the_shape_check(self):
        depth = rrs.MAX_JSON_DEPTH
        result = rrs.read_legacy_route_setting(self.write_raw(b'[' * depth + b']' * depth))
        self.assertRefused(result, rrs.ROUTE_SETTING_SHAPE_INVALID)

    def test_brackets_inside_strings_do_not_count_toward_depth(self):
        text = '[' * (rrs.MAX_JSON_DEPTH * 2) + '\\"'
        result = rrs.read_legacy_route_setting(self.write_json({'route': 'mac', 'note': text}))
        self.assertRefused(result, rrs.ROUTE_SETTING_SHAPE_INVALID)

    def test_oversized_file_is_refused(self):
        filler = 'x' * (rrs.MAX_SETTING_BYTES + 1)
        result = rrs.read_legacy_route_setting(self.write_json({'route': 'mac', 'pad': filler}))
        self.assertRefused(result, rrs.ROUTE_SETTING_TOO_LARGE)

    def test_invalid_path_argument_is_refused(self):
        for bad in ('', 'relative/route-setting.json', None, 7, b'/tmp/x', '/tmp/a\x00b'):
            with self.subTest(bad=bad):
                self.assertRefused(rrs.read_legacy_route_setting(bad), rrs.ROUTE_SETTING_PATH_INVALID)


class NonRegularPathTest(_TempDirCase):
    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'needs os.mkfifo')
    def test_fifo_with_no_writer_is_refused_without_blocking(self):
        os.mkfifo(self.path)
        result = self.read_without_blocking(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_NOT_REGULAR)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'needs os.mkfifo')
    def test_symlink_to_fifo_is_refused_without_blocking(self):
        fifo = self.root / 'pipe'
        os.mkfifo(fifo)
        os.symlink(fifo, self.path)
        result = self.read_without_blocking(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_NOT_REGULAR)

    def test_symlink_to_regular_file_is_refused(self):
        target = self.root / 'real.json'
        target.write_text(json.dumps({'route': 'mac'}), encoding='utf-8')
        os.symlink(target, self.path)
        result = self.read_without_blocking(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_NOT_REGULAR)

    def test_dangling_symlink_is_refused_not_mac(self):
        os.symlink(self.root / 'nowhere.json', self.path)
        result = self.read_without_blocking(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_NOT_REGULAR)

    def test_directory_is_refused(self):
        self.path.mkdir()
        result = self.read_without_blocking(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_NOT_REGULAR)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'needs os.mkfifo')
    def test_fifo_swapped_in_after_lstat_is_refused_without_blocking(self):
        # lstat reports a regular file; the open then meets a FIFO. The
        # non-blocking open returns and fstat refuses it.
        regular = self.root / 'regular.json'
        regular.write_text(json.dumps({'route': 'mac'}), encoding='utf-8')
        os.mkfifo(self.path)
        real_lstat = os.lstat
        regular_info = real_lstat(regular)

        def fake_lstat(path, *args, **kwargs):
            if os.fspath(path) == str(self.path):
                return regular_info
            return real_lstat(path, *args, **kwargs)

        with mock.patch.object(rrs.os, 'lstat', side_effect=fake_lstat):
            result = self.read_without_blocking(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_NOT_REGULAR)


class UnreadableSettingTest(_TempDirCase):
    def test_open_failure_is_refused_not_mac(self):
        self.write_json({'route': 'mac'})
        with mock.patch.object(rrs.os, 'open', side_effect=PermissionError()):
            result = rrs.read_legacy_route_setting(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_UNREADABLE)

    def test_file_vanishing_after_lstat_is_refused_not_mac(self):
        self.write_json({'route': 'mac'})
        with mock.patch.object(rrs.os, 'open', side_effect=FileNotFoundError()):
            result = rrs.read_legacy_route_setting(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_UNREADABLE)

    def test_lstat_failure_other_than_absent_is_refused(self):
        with mock.patch.object(rrs.os, 'lstat', side_effect=PermissionError()):
            result = rrs.read_legacy_route_setting(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_UNREADABLE)

    def test_parent_that_is_a_file_is_refused(self):
        parent = self.root / 'not-a-dir'
        parent.write_text('x', encoding='utf-8')
        result = rrs.read_legacy_route_setting(parent / 'route-setting.json')
        self.assertRefused(result, rrs.ROUTE_SETTING_UNREADABLE)

    def test_read_failure_is_refused(self):
        self.write_json({'route': 'mac'})
        with mock.patch.object(rrs.os, 'read', side_effect=OSError()):
            result = rrs.read_legacy_route_setting(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_UNREADABLE)

    def test_file_swapped_after_lstat_is_refused(self):
        other = self.root / 'other.json'
        other.write_text(json.dumps({'route': 'mac'}), encoding='utf-8')
        self.write_json({'route': 'mac'})
        other_info = os.lstat(other)
        with mock.patch.object(rrs.os, 'lstat', return_value=other_info):
            result = rrs.read_legacy_route_setting(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_CHANGED)

    def test_file_owned_by_another_user_is_refused(self):
        self.write_json({'route': 'mac'})
        owner = os.lstat(self.path).st_uid
        with mock.patch.object(rrs.os, 'getuid', return_value=owner + 1):
            result = rrs.read_legacy_route_setting(self.path)
        self.assertRefused(result, rrs.ROUTE_SETTING_NOT_OWNED)


if __name__ == '__main__':
    unittest.main()
