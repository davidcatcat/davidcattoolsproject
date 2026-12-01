"""Tests for llmtool.route_config_apply using a temporary HOME only."""

from __future__ import annotations

import copy
import hashlib
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from llmtool.config_override import (
    SHIPPED_DEFAULT,
    USER_OVERRIDE,
    USER_OVERRIDE_INVALID_CODE,
)
from llmtool.route_config_apply import (
    DEVELOPER_ROUTES_RESOURCE,
    ROUTE_CONFIG_DIGEST_MISMATCH_CODE,
    ROUTE_CONFIG_INVALID_CODE,
    RouteConfigApplyError,
    apply_route_config,
    preview_route_config,
)


def _valid_route_document(*, effort: str = 'medium') -> dict[str, object]:
    return {
        'schema_version': 1,
        'routes': {
            'agy': {
                'executable': 'agy',
                'default_model': 'gemini-4-hydrogen-medium',
                'default_effort': effort,
                'denied_dirs': ['.gemini'],
                'state_dirs': {'policy': 'private-temp-only'},
            },
        },
    }


class RouteConfigApplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        clean_env = {
            k: v for k, v in os.environ.items()
            if k != 'XDG_CONFIG_HOME'
        }
        clean_env['HOME'] = str(self.home)
        self._env_patch = mock.patch.dict(os.environ, clean_env, clear=True)
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmp.cleanup()

    @property
    def _config_dir(self) -> Path:
        return self.home / '.config' / 'llmtool'

    @property
    def _target_file(self) -> Path:
        return self._config_dir / DEVELOPER_ROUTES_RESOURCE

    def test_preview_returns_canonical_bytes_sha256_source_diff_and_writes_nothing(self) -> None:
        doc = _valid_route_document(effort='high')
        preview = preview_route_config(doc)

        self.assertIsInstance(preview.canonical_bytes, bytes)
        self.assertEqual(
            preview.sha256,
            hashlib.sha256(preview.canonical_bytes).hexdigest(),
        )
        self.assertEqual(preview.source, SHIPPED_DEFAULT)
        self.assertIn('--- SHIPPED_DEFAULT', preview.diff)
        self.assertIn('+++ PROPOSED', preview.diff)
        self.assertIn('"default_effort": "high"', preview.diff)
        self.assertFalse((self.home / '.config').exists())
        self.assertFalse(self._target_file.exists())

    def test_apply_creates_owner_only_dir_writes_file_and_is_noop_on_repeat(self) -> None:
        doc = _valid_route_document(effort='low')
        preview = preview_route_config(doc)

        first = apply_route_config(preview.sha256, doc)
        self.assertTrue(first.wrote)
        self.assertEqual(first.path, self._target_file)
        self.assertEqual(first.sha256, preview.sha256)
        self.assertTrue(self._config_dir.is_dir())
        self.assertEqual(stat.S_IMODE(self._config_dir.stat().st_mode), 0o700)
        self.assertEqual(list(self._config_dir.iterdir()), [self._target_file])
        self.assertEqual(self._target_file.read_bytes(), preview.canonical_bytes)

        first_stat = self._target_file.stat()

        second_preview = preview_route_config(doc)
        self.assertEqual(second_preview.source, USER_OVERRIDE)
        self.assertEqual(second_preview.diff, '')

        second = apply_route_config(preview.sha256, doc)
        self.assertFalse(second.wrote)
        self.assertEqual(second.path, self._target_file)
        self.assertEqual(second.sha256, preview.sha256)
        self.assertEqual(self._target_file.stat().st_ino, first_stat.st_ino)
        self.assertEqual(self._target_file.read_bytes(), preview.canonical_bytes)

    def test_apply_refuses_stale_or_changed_digest_without_showing_values(self) -> None:
        doc = _valid_route_document(effort='medium')
        preview = preview_route_config(doc)
        stale_digest = '0' * 64

        with self.assertRaises(RouteConfigApplyError) as ctx:
            apply_route_config(stale_digest, doc)
        self.assertEqual(ctx.exception.code, ROUTE_CONFIG_DIGEST_MISMATCH_CODE)
        self.assertEqual(str(ctx.exception), ROUTE_CONFIG_DIGEST_MISMATCH_CODE)
        self.assertNotIn(stale_digest, str(ctx.exception))
        self.assertNotIn(preview.sha256, str(ctx.exception))
        self.assertFalse(self._target_file.exists())

        changed_doc = copy.deepcopy(doc)
        changed_doc['routes']['agy']['default_effort'] = 'high'
        with self.assertRaises(RouteConfigApplyError) as changed_ctx:
            apply_route_config(preview.sha256, changed_doc)
        self.assertEqual(changed_ctx.exception.code, ROUTE_CONFIG_DIGEST_MISMATCH_CODE)
        self.assertFalse(self._target_file.exists())

    def test_unknown_key_refuses_through_strict_loader_with_no_values(self) -> None:
        bad_doc = _valid_route_document()
        bad_doc['unexpected_top_key'] = 'sentinel_value_123'

        with self.assertRaises(RouteConfigApplyError) as preview_ctx:
            preview_route_config(bad_doc)
        self.assertEqual(preview_ctx.exception.code, ROUTE_CONFIG_INVALID_CODE)
        self.assertEqual(str(preview_ctx.exception), ROUTE_CONFIG_INVALID_CODE)
        self.assertNotIn('unexpected_top_key', str(preview_ctx.exception))
        self.assertNotIn('sentinel_value_123', str(preview_ctx.exception))

        with self.assertRaises(RouteConfigApplyError) as apply_ctx:
            apply_route_config('a' * 64, bad_doc)
        self.assertEqual(apply_ctx.exception.code, ROUTE_CONFIG_INVALID_CODE)
        self.assertFalse(self._target_file.exists())

    def test_existing_symlink_refuses_and_is_left_untouched(self) -> None:
        self._config_dir.mkdir(parents=True, mode=0o700)
        outside_target = self.home / 'outside-sentinel.json'
        outside_target.write_text('{"sentinel": "keep"}\n', encoding='utf-8')
        self._target_file.symlink_to(outside_target)

        doc = _valid_route_document(effort='low')
        with self.assertRaises(RouteConfigApplyError) as preview_ctx:
            preview_route_config(doc)
        self.assertEqual(preview_ctx.exception.code, USER_OVERRIDE_INVALID_CODE)
        self.assertEqual(str(preview_ctx.exception), USER_OVERRIDE_INVALID_CODE)
        self.assertNotIn(str(self.home), str(preview_ctx.exception))

        with self.assertRaises(RouteConfigApplyError) as apply_ctx:
            apply_route_config('0' * 64, doc)
        self.assertEqual(apply_ctx.exception.code, USER_OVERRIDE_INVALID_CODE)
        self.assertTrue(self._target_file.is_symlink())
        self.assertEqual(
            outside_target.read_text(encoding='utf-8'),
            '{"sentinel": "keep"}\n',
        )

    def test_existing_non_regular_file_refuses_and_is_left_untouched(self) -> None:
        self._config_dir.mkdir(parents=True, mode=0o700)
        self._target_file.mkdir(mode=0o700)
        marker = self._target_file / 'marker.txt'
        marker.write_text('keep', encoding='utf-8')

        doc = _valid_route_document(effort='low')
        with self.assertRaises(RouteConfigApplyError) as preview_ctx:
            preview_route_config(doc)
        self.assertEqual(preview_ctx.exception.code, USER_OVERRIDE_INVALID_CODE)
        self.assertEqual(str(preview_ctx.exception), USER_OVERRIDE_INVALID_CODE)

        with self.assertRaises(RouteConfigApplyError) as apply_ctx:
            apply_route_config('0' * 64, doc)
        self.assertEqual(apply_ctx.exception.code, USER_OVERRIDE_INVALID_CODE)
        self.assertTrue(self._target_file.is_dir())
        self.assertFalse(self._target_file.is_symlink())
        self.assertEqual(marker.read_text(encoding='utf-8'), 'keep')

    def test_symlink_swapped_before_write_helper_when_missing_refuses_and_stays_untouched(self) -> None:
        doc = _valid_route_document(effort='low')
        preview = preview_route_config(doc)
        outside_target = self.home / 'outside-sentinel.json'
        outside_target.write_text('{"sentinel": "keep"}\n', encoding='utf-8')

        from llmtool import route_config_apply as apply_mod

        real_write = apply_mod.write_project_file

        def swap_before_write(path: Path, raw: bytes) -> Path:
            self._target_file.symlink_to(outside_target)
            return real_write(path, raw)

        with mock.patch.object(apply_mod, 'write_project_file', side_effect=swap_before_write):
            with self.assertRaises(RouteConfigApplyError) as ctx:
                apply_route_config(preview.sha256, doc)

        self.assertEqual(ctx.exception.code, USER_OVERRIDE_INVALID_CODE)
        self.assertTrue(self._target_file.is_symlink())
        self.assertEqual(list(self._config_dir.iterdir()), [self._target_file])
        self.assertEqual(
            outside_target.read_text(encoding='utf-8'),
            '{"sentinel": "keep"}\n',
        )

    def test_symlink_swapped_before_write_helper_when_regular_exists_refuses_and_stays_untouched(self) -> None:
        doc_v1 = _valid_route_document(effort='low')
        preview_v1 = preview_route_config(doc_v1)
        apply_route_config(preview_v1.sha256, doc_v1)

        doc_v2 = _valid_route_document(effort='high')
        preview_v2 = preview_route_config(doc_v2)
        outside_target = self.home / 'outside-sentinel.json'
        outside_target.write_text('{"sentinel": "keep"}\n', encoding='utf-8')

        from llmtool import route_config_apply as apply_mod

        real_write = apply_mod.write_project_file

        def swap_before_write(path: Path, raw: bytes) -> Path:
            self._target_file.unlink()
            self._target_file.symlink_to(outside_target)
            return real_write(path, raw)

        with mock.patch.object(apply_mod, 'write_project_file', side_effect=swap_before_write):
            with self.assertRaises(RouteConfigApplyError) as ctx:
                apply_route_config(preview_v2.sha256, doc_v2)

        self.assertEqual(ctx.exception.code, USER_OVERRIDE_INVALID_CODE)
        self.assertTrue(self._target_file.is_symlink())
        self.assertEqual(list(self._config_dir.iterdir()), [self._target_file])
        self.assertEqual(
            outside_target.read_text(encoding='utf-8'),
            '{"sentinel": "keep"}\n',
        )


if __name__ == '__main__':
    unittest.main()
