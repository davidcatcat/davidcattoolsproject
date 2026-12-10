"""#3643: OpenCode Developer route has no read-size limit, matching other AI routes."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import developer_routes
from llmtool import opencode_direct_developer as ocd
from llmtool import read_scope_advice as advice
from llmtool.developer_routes import (
    RouteError,
    base as routes_base,
    load_route_config,
    resolve_route_max_diff_bytes,
    resolve_route_max_prompt_bytes,
    resolve_route_timeout,
)

import test_opencode_direct_developer as ocd_tests


class OpenCodeNoReadSizeLimit3643Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='llmtool-opencode-3643-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def _run_opencode(self, read_paths, write_paths):
        case = ocd_tests.DirectOpenCodeDeveloperTests(
            methodName='test_run_uses_noninteractive_json_cli_and_returns_real_exit_metadata')
        case.root = self.root
        cli = case.fake_cli(case.event('step_start') + '\n')
        # The fake CLI is a real process. Give the version probe a bound well
        # above the 5-second production default and the run the route's own
        # default bound, so a slow test machine cannot time either one out.
        with patch('llmtool.opencode_direct_developer.worker_dispatch.authorize_dispatch'), \
                patch.object(ocd, 'VERSION_TIMEOUT_SECONDS', 60):
            return ocd.run(
                root=self.root,
                read_paths=read_paths,
                write_paths=write_paths,
                prompt='bounded task prompt',
                prelaunch_validate=lambda: True,
                dispatch_store=object(),
                dispatch_task_id='a' * 32,
                executable=cli,
            )

    def test_single_read_file_over_5_mib_passes_prelaunch_screen_and_run(self):
        size = 5 * 1024 * 1024 + 128
        (self.root / 'large.py').write_bytes(b'x' * size)
        total, count, digest, entries = ocd._screen_sources(self.root, ['large.py'])
        self.assertEqual(total, size)
        self.assertEqual(count, 1)
        self.assertEqual(len(digest), 64)
        self.assertEqual(entries[0]['size'], size)
        self.assertEqual(
            entries[0]['sha256'],
            hashlib.sha256(b'x' * size).hexdigest(),
        )

        result = self._run_opencode(['large.py'], ['large.py'])
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.source_bytes, size)
        self.assertEqual(result.source_manifest_sha256, digest)

    def test_read_list_total_over_5_mib_passes_prelaunch_screen_and_run(self):
        part_size = 3 * 1024 * 1024
        (self.root / 'part1.py').write_bytes(b'a' * part_size)
        (self.root / 'part2.py').write_bytes(b'b' * part_size)
        total, count, digest, entries = ocd._screen_sources(
            self.root, ['part1.py', 'part2.py'])
        self.assertEqual(total, 2 * part_size)
        self.assertEqual(count, 2)
        self.assertEqual(len(digest), 64)
        self.assertEqual([e['size'] for e in entries], [part_size, part_size])

        result = self._run_opencode(['part1.py', 'part2.py'], ['part1.py'])
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.source_bytes, 2 * part_size)
        self.assertEqual(result.source_manifest_sha256, digest)

    def test_route_config_and_loader_reject_retired_read_size_limits(self):
        config = load_route_config()
        opencode = config['routes']['opencode']
        self.assertNotIn('max_source_file_bytes', opencode)
        self.assertNotIn('max_source_total_bytes', opencode)
        self.assertNotIn('max_source_file_bytes', routes_base.ROUTE_LIMIT_KEYS)
        self.assertNotIn('max_source_total_bytes', routes_base.ROUTE_LIMIT_KEYS)

        for module in (developer_routes, routes_base, ocd):
            for name in (
                'max_source_file_bytes_ok',
                'max_source_total_bytes_ok',
                'resolve_route_max_source_file_bytes',
                'resolve_route_max_source_total_bytes',
                'resolved_max_source_file_bytes',
                'resolved_max_source_total_bytes',
                'DEFAULT_MAX_SOURCE_FILE_BYTES',
                'DEFAULT_MAX_SOURCE_TOTAL_BYTES',
            ):
                self.assertFalse(hasattr(module, name), f'{module.__name__}.{name} still exists')

        for route_name in ('opencode', 'agy', 'claude', 'gw-agent'):
            for retired_key in ('max_source_file_bytes', 'max_source_total_bytes'):
                with self.subTest(route=route_name, key=retired_key):
                    broken = json.loads(json.dumps(config))
                    broken['routes'][route_name][retired_key] = 5242880
                    path = self.root / f'{route_name}_{retired_key}.json'
                    path.write_text(json.dumps(broken), encoding='utf-8')
                    with self.assertRaises(RouteError) as caught:
                        load_route_config(path)
                    self.assertEqual(caught.exception.code, 'ROUTE_CONFIG_INVALID')

    def test_other_prelaunch_source_checks_and_digest_binding_remain(self):
        # Non-regular file (directory) -> OPENCODE_SOURCE_INVALID
        (self.root / 'subdir').mkdir()
        with self.assertRaises(ocd.DirectOpenCodeError) as caught:
            ocd._screen_sources(self.root, ['subdir'])
        self.assertEqual(caught.exception.direct_opencode_code, 'OPENCODE_SOURCE_INVALID')

        # Hard link (st_nlink > 1) -> OPENCODE_SOURCE_INVALID
        (self.root / 'orig.py').write_text('x = 1\n', encoding='utf-8')
        os.link(self.root / 'orig.py', self.root / 'hardlink.py')
        with self.assertRaises(ocd.DirectOpenCodeError) as caught:
            ocd._screen_sources(self.root, ['orig.py'])
        self.assertEqual(caught.exception.direct_opencode_code, 'OPENCODE_SOURCE_INVALID')

        # Symlink -> OPENCODE_SCOPE_INVALID in _valid_paths, OPENCODE_SOURCE_UNAVAILABLE in _screen_sources
        (self.root / 'target.py').write_text('x = 2\n', encoding='utf-8')
        (self.root / 'symlink.py').symlink_to(self.root / 'target.py')
        with self.assertRaises(ocd.DirectOpenCodeError) as caught:
            ocd._valid_paths(self.root, ['symlink.py'], ['symlink.py'])
        self.assertEqual(caught.exception.direct_opencode_code, 'OPENCODE_SCOPE_INVALID')
        with self.assertRaises(ocd.DirectOpenCodeError) as caught:
            ocd._screen_sources(self.root, ['symlink.py'])
        self.assertEqual(caught.exception.direct_opencode_code, 'OPENCODE_SOURCE_UNAVAILABLE')

        # Non-UTF-8 content -> OPENCODE_SOURCE_INVALID
        (self.root / 'binary.py').write_bytes(b'\xff\xfe\x00')
        with self.assertRaises(ocd.DirectOpenCodeError) as caught:
            ocd._screen_sources(self.root, ['binary.py'])
        self.assertEqual(caught.exception.direct_opencode_code, 'OPENCODE_SOURCE_INVALID')

        # File changed during read -> OPENCODE_SOURCE_CHANGED
        (self.root / 'changing.py').write_text('before\n', encoding='utf-8')
        real_read = os.read
        target_ino = (self.root / 'changing.py').stat().st_ino
        mutated = {'done': False}

        def mutating_read(fd, n):
            data = real_read(fd, n)
            if not mutated['done'] and os.fstat(fd).st_ino == target_ino:
                mutated['done'] = True
                info = os.stat(self.root / 'changing.py')
                os.utime(self.root / 'changing.py',
                         ns=(info.st_atime_ns, info.st_mtime_ns + 10 ** 9))
            return data

        with patch('llmtool.opencode_direct_developer.os.read', mutating_read):
            with self.assertRaises(ocd.DirectOpenCodeError) as caught:
                ocd._screen_sources(self.root, ['changing.py'])
        self.assertEqual(caught.exception.direct_opencode_code, 'OPENCODE_SOURCE_CHANGED')

        # Missing file -> recorded as exists=False and bound into digest
        _, _, missing_digest, missing_entries = ocd._screen_sources(
            self.root, ['missing.py'])
        self.assertEqual(missing_entries, [{'path': 'missing.py', 'exists': False}])
        self.assertEqual(len(missing_digest), 64)

        # Digest binding: changing content changes source_manifest_sha256
        (self.root / 'bound.py').write_text('v1\n', encoding='utf-8')
        _, _, d1, e1 = ocd._screen_sources(self.root, ['bound.py'])
        (self.root / 'bound.py').write_text('v2\n', encoding='utf-8')
        _, _, d2, e2 = ocd._screen_sources(self.root, ['bound.py'])
        self.assertNotEqual(e1[0]['sha256'], e2[0]['sha256'])
        self.assertNotEqual(d1, d2)

    def test_prompt_diff_timeout_and_other_route_fields_unchanged(self):
        config = load_route_config()
        for route in ('agy', 'claude', 'opencode'):
            self.assertEqual(resolve_route_max_prompt_bytes(route), 5242880)
            self.assertEqual(resolve_route_max_diff_bytes(route), 5242880)
            self.assertEqual(resolve_route_timeout(route), 10800)
            self.assertEqual(config['routes'][route]['max_timeout'], 18000)
        self.assertEqual(resolve_route_timeout('gw-agent'), 10800)
        self.assertEqual(config['routes']['gw-agent']['max_timeout'], 18000)

    def test_read_scope_advice_no_longer_warns_on_opencode_read_size(self):
        size = 5 * 1024 * 1024 + 64
        (self.root / 'big.py').write_bytes(b'x' * size)
        self.assertEqual(advice.route_size_limits('opencode'), {})
        self.assertEqual(advice.size_items('opencode', self.root, ['big.py'], []), [])
        items = advice.spec_advice_items(
            root=self.root,
            read_paths=['big.py'],
            write_paths=['big.py'],
            texts=['Update big.py.'],
            provider='opencode',
        )
        kinds = {item['kind'] for item in items}
        self.assertNotIn(advice.READ_FILE_TOO_LARGE, kinds)
        self.assertNotIn(advice.READ_TOTAL_TOO_LARGE, kinds)


if __name__ == '__main__':
    unittest.main()
