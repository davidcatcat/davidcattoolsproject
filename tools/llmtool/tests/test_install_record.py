"""Tests for per-user npm install record storage (A13.4 section 7).

All tests run against a temporary HOME directory with synthetic package
metadata only. No network, npm, or Git calls are performed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import artifact_identity, install_record, user_config_paths


def _synthetic_integrity(seed: bytes = b'synthetic-package-payload') -> str:
    digest = hashlib.sha512(seed).digest()
    return 'sha512-' + base64.b64encode(digest).decode('ascii')


class InstallRecordTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.home = self._tmpdir.name
        self._env_patch = mock.patch.dict(
            os.environ,
            {'HOME': self.home},
            clear=True,
        )
        self._env_patch.start()
        self.name = '@example/synthetic-pkg'
        self.version = '1.2.3'
        self.integrity = _synthetic_integrity()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmpdir.cleanup()

    def _record_path(self) -> Path:
        return Path(self.home) / '.config' / 'llmtool' / install_record.INSTALL_RECORD_FILENAME

    def _assert_no_values_leaked(self, exc: Exception, *values: object) -> None:
        message = str(exc)
        for value in values:
            if isinstance(value, str) and value:
                self.assertNotIn(value, message)

    def test_read_missing_file_returns_none(self) -> None:
        self.assertIsNone(install_record.read_install_record())

    def test_write_and_read_roundtrip_accepted_by_artifact_identity(self) -> None:
        written_path = install_record.write_install_record(
            self.name,
            self.version,
            self.integrity,
        )
        self.assertEqual(written_path, self._record_path())

        record = install_record.read_install_record()
        self.assertEqual(
            record,
            {
                'name': self.name,
                'version': self.version,
                'integrity': self.integrity,
            },
        )
        observed = {
            'name': self.name,
            'version': self.version,
            'integrity': self.integrity,
        }
        self.assertEqual(
            artifact_identity.check_artifact_identity(record, observed),
            artifact_identity.ARTIFACT_IDENTITY_MATCH,
        )
        mismatched = {
            'name': self.name,
            'version': '9.9.9',
            'integrity': self.integrity,
        }
        self.assertEqual(
            artifact_identity.check_artifact_identity(record, mismatched),
            artifact_identity.ARTIFACT_IDENTITY_MISMATCH,
        )

    def test_directory_and_file_are_owner_only(self) -> None:
        path = install_record.write_install_record(
            self.name,
            self.version,
            self.integrity,
        )
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_write_replaces_existing_regular_file_atomically(self) -> None:
        install_record.write_install_record(self.name, '1.0.0', self.integrity)
        new_integrity = _synthetic_integrity(b'synthetic-package-v2')
        path = install_record.write_install_record(self.name, '2.0.0', new_integrity)

        record = install_record.read_install_record()
        self.assertEqual(
            record,
            {
                'name': self.name,
                'version': '2.0.0',
                'integrity': new_integrity,
            },
        )
        entries = [p.name for p in path.parent.iterdir()]
        self.assertEqual(entries, [install_record.INSTALL_RECORD_FILENAME])

    def test_write_rejects_invalid_name_version_or_integrity(self) -> None:
        oversized = 'a' * (install_record.MAX_FIELD_LENGTH + 1)
        bad_names = (None, 123, '', '   ', oversized)
        for bad_name in bad_names:
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(install_record.InstallRecordError) as ctx:
                    install_record.write_install_record(
                        bad_name,
                        self.version,
                        self.integrity,
                    )
                self.assertEqual(
                    ctx.exception.code,
                    install_record.INSTALL_RECORD_INVALID_NAME,
                )
                self._assert_no_values_leaked(
                    ctx.exception, bad_name, self.version, self.integrity
                )

        bad_versions = (None, 456, '', '  ', oversized)
        for bad_version in bad_versions:
            with self.subTest(bad_version=bad_version):
                with self.assertRaises(install_record.InstallRecordError) as ctx:
                    install_record.write_install_record(
                        self.name,
                        bad_version,
                        self.integrity,
                    )
                self.assertEqual(
                    ctx.exception.code,
                    install_record.INSTALL_RECORD_INVALID_VERSION,
                )
                self._assert_no_values_leaked(
                    ctx.exception, self.name, bad_version, self.integrity
                )

        short_b64 = base64.b64encode(b'short').decode('ascii')
        bad_integrities = (
            None,
            789,
            'missing-prefix',
            'sha256-' + base64.b64encode(b'x' * 32).decode('ascii'),
            'sha512-not_valid_base64!',
            'sha512-' + short_b64,
        )
        for bad_integrity in bad_integrities:
            with self.subTest(bad_integrity=bad_integrity):
                with self.assertRaises(install_record.InstallRecordError) as ctx:
                    install_record.write_install_record(
                        self.name,
                        self.version,
                        bad_integrity,
                    )
                self.assertEqual(
                    ctx.exception.code,
                    install_record.INSTALL_RECORD_INVALID_INTEGRITY,
                )
                self._assert_no_values_leaked(
                    ctx.exception, self.name, self.version, bad_integrity
                )

        self.assertFalse(self._record_path().exists())

    def test_write_refuses_existing_symlink_and_leaves_untouched(self) -> None:
        record_path = self._record_path()
        record_path.parent.mkdir(parents=True, mode=0o700)
        os.chmod(record_path.parent, 0o700)

        target = Path(self.home) / 'untouched.txt'
        target.write_text('original', encoding='utf-8')
        record_path.symlink_to(target)

        with self.assertRaises(install_record.InstallRecordError) as ctx:
            install_record.write_install_record(
                self.name,
                self.version,
                self.integrity,
            )
        self.assertEqual(ctx.exception.code, install_record.INSTALL_RECORD_UNSAFE_TARGET)
        self.assertTrue(record_path.is_symlink())
        self.assertEqual(target.read_text(encoding='utf-8'), 'original')

    def test_write_refuses_concurrent_symlink_when_initially_absent(self) -> None:
        record_path = self._record_path()
        target = Path(self.home) / 'untouched-absent.txt'
        target.write_text('original', encoding='utf-8')
        real_write = install_record.write_project_file

        def place_symlink_during_write(path: Path, raw: bytes) -> Path:
            result = real_write(path, raw)
            record_path.symlink_to(target)
            return result

        with mock.patch.object(
            install_record,
            'write_project_file',
            side_effect=place_symlink_during_write,
        ):
            with self.assertRaises(install_record.InstallRecordError) as ctx:
                install_record.write_install_record(
                    self.name,
                    self.version,
                    self.integrity,
                )
        self.assertEqual(ctx.exception.code, install_record.INSTALL_RECORD_UNSAFE_TARGET)
        self.assertTrue(record_path.is_symlink())
        self.assertEqual(target.read_text(encoding='utf-8'), 'original')
        entries = [p.name for p in record_path.parent.iterdir()]
        self.assertEqual(entries, [install_record.INSTALL_RECORD_FILENAME])

    def test_write_refuses_concurrent_symlink_replacing_existing_file(self) -> None:
        record_path = install_record.write_install_record(
            self.name,
            '1.0.0',
            self.integrity,
        )
        target = Path(self.home) / 'untouched-existing.txt'
        target.write_text('original', encoding='utf-8')
        real_write = install_record.write_project_file

        def swap_symlink_during_write(path: Path, raw: bytes) -> Path:
            result = real_write(path, raw)
            record_path.unlink()
            record_path.symlink_to(target)
            return result

        with mock.patch.object(
            install_record,
            'write_project_file',
            side_effect=swap_symlink_during_write,
        ):
            with self.assertRaises(install_record.InstallRecordError) as ctx:
                install_record.write_install_record(
                    self.name,
                    self.version,
                    self.integrity,
                )
        self.assertEqual(ctx.exception.code, install_record.INSTALL_RECORD_UNSAFE_TARGET)
        self.assertTrue(record_path.is_symlink())
        self.assertEqual(target.read_text(encoding='utf-8'), 'original')
        entries = [p.name for p in record_path.parent.iterdir()]
        self.assertEqual(entries, [install_record.INSTALL_RECORD_FILENAME])

    def test_write_refuses_existing_directory_at_record_path(self) -> None:
        record_path = self._record_path()
        record_path.parent.mkdir(parents=True, mode=0o700)
        os.chmod(record_path.parent, 0o700)
        record_path.mkdir(mode=0o700)

        with self.assertRaises(install_record.InstallRecordError) as ctx:
            install_record.write_install_record(
                self.name,
                self.version,
                self.integrity,
            )
        self.assertEqual(ctx.exception.code, install_record.INSTALL_RECORD_UNSAFE_TARGET)
        self.assertTrue(record_path.is_dir())

    def test_write_refuses_non_private_or_symlinked_config_dir(self) -> None:
        config_dir = self._record_path().parent
        config_dir.parent.mkdir(parents=True, mode=0o700)
        config_dir.mkdir(mode=0o755)
        os.chmod(config_dir, 0o755)

        with self.assertRaises(install_record.InstallRecordError) as ctx:
            install_record.write_install_record(
                self.name,
                self.version,
                self.integrity,
            )
        self.assertEqual(
            ctx.exception.code,
            install_record.INSTALL_RECORD_DIRECTORY_NOT_PRIVATE,
        )

    def test_read_refuses_symlink_live_and_dangling(self) -> None:
        record_path = self._record_path()
        record_path.parent.mkdir(parents=True, mode=0o700)
        os.chmod(record_path.parent, 0o700)

        dangling_target = Path(self.home) / 'does-not-exist.json'
        record_path.symlink_to(dangling_target)
        with self.assertRaises(install_record.InstallRecordError) as ctx:
            install_record.read_install_record()
        self.assertEqual(ctx.exception.code, install_record.INSTALL_RECORD_SYMLINK)

        record_path.unlink()
        live_target = Path(self.home) / 'real.json'
        live_target.write_text(
            json.dumps(
                {
                    'name': self.name,
                    'version': self.version,
                    'integrity': self.integrity,
                }
            ),
            encoding='utf-8',
        )
        record_path.symlink_to(live_target)
        with self.assertRaises(install_record.InstallRecordError) as ctx:
            install_record.read_install_record()
        self.assertEqual(ctx.exception.code, install_record.INSTALL_RECORD_SYMLINK)
        self._assert_no_values_leaked(
            ctx.exception, self.name, self.version, self.integrity
        )

    def test_read_refuses_non_owner_only_file_mode(self) -> None:
        record_path = install_record.write_install_record(
            self.name,
            self.version,
            self.integrity,
        )
        for mode in (0o644, 0o640, 0o604):
            with self.subTest(mode=oct(mode)):
                os.chmod(record_path, mode)
                with self.assertRaises(install_record.InstallRecordError) as ctx:
                    install_record.read_install_record()
                self.assertEqual(
                    ctx.exception.code,
                    install_record.INSTALL_RECORD_UNREADABLE,
                )
                self._assert_no_values_leaked(
                    ctx.exception, self.name, self.version, self.integrity
                )

    def test_read_refuses_non_regular_file(self) -> None:
        record_path = self._record_path()
        record_path.parent.mkdir(parents=True, mode=0o700)
        os.chmod(record_path.parent, 0o700)
        record_path.mkdir(mode=0o700)

        with self.assertRaises(install_record.InstallRecordError) as ctx:
            install_record.read_install_record()
        self.assertEqual(
            ctx.exception.code,
            install_record.INSTALL_RECORD_NOT_REGULAR_FILE,
        )

    def test_read_refuses_oversized_file(self) -> None:
        record_path = self._record_path()
        record_path.parent.mkdir(parents=True, mode=0o700)
        os.chmod(record_path.parent, 0o700)
        record_path.write_bytes(b'x' * (install_record.MAX_RECORD_BYTES + 1))

        with self.assertRaises(install_record.InstallRecordError) as ctx:
            install_record.read_install_record()
        self.assertEqual(ctx.exception.code, install_record.INSTALL_RECORD_TOO_LARGE)

    def test_read_refuses_non_utf8(self) -> None:
        record_path = self._record_path()
        record_path.parent.mkdir(parents=True, mode=0o700)
        os.chmod(record_path.parent, 0o700)
        record_path.write_bytes(b'\xff\xfe\xfd')

        with self.assertRaises(install_record.InstallRecordError) as ctx:
            install_record.read_install_record()
        self.assertEqual(ctx.exception.code, install_record.INSTALL_RECORD_INVALID_UTF8)

    def test_read_refuses_non_json(self) -> None:
        record_path = self._record_path()
        record_path.parent.mkdir(parents=True, mode=0o700)
        os.chmod(record_path.parent, 0o700)
        record_path.write_text('{not-valid-json', encoding='utf-8')

        with self.assertRaises(install_record.InstallRecordError) as ctx:
            install_record.read_install_record()
        self.assertEqual(ctx.exception.code, install_record.INSTALL_RECORD_INVALID_JSON)

    def test_read_refuses_wrongly_shaped_json(self) -> None:
        record_path = self._record_path()
        record_path.parent.mkdir(parents=True, mode=0o700)
        os.chmod(record_path.parent, 0o700)

        invalid_payloads = (
            [],
            {'name': self.name, 'version': self.version},
            {
                'name': self.name,
                'version': self.version,
                'integrity': self.integrity,
                'extra': 'unexpected',
            },
            {
                'name': 123,
                'version': self.version,
                'integrity': self.integrity,
            },
            {
                'name': '',
                'version': self.version,
                'integrity': self.integrity,
            },
            {
                'name': self.name,
                'version': self.version,
                'integrity': 'sha256-invalid',
            },
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                record_path.write_text(json.dumps(payload), encoding='utf-8')
                with self.assertRaises(install_record.InstallRecordError) as ctx:
                    install_record.read_install_record()
                self.assertEqual(
                    ctx.exception.code,
                    install_record.INSTALL_RECORD_INVALID_SHAPE,
                )
                self._assert_no_values_leaked(
                    ctx.exception, self.name, self.version, self.integrity
                )

    def test_xdg_config_home_respected_and_relative_rejected(self) -> None:
        xdg_dir = Path(self.home) / 'custom-xdg'
        with mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': str(xdg_dir)}):
            path = install_record.write_install_record(
                self.name,
                self.version,
                self.integrity,
            )
            self.assertEqual(
                path,
                xdg_dir / install_record.INSTALL_RECORD_FILENAME,
            )
            self.assertEqual(
                install_record.read_install_record()['version'],
                self.version,
            )

        with mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': 'relative/path'}):
            with self.assertRaises(install_record.InstallRecordError) as ctx:
                install_record.read_install_record()
            self.assertEqual(
                ctx.exception.code,
                user_config_paths.CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
            )

    def test_no_network_or_subprocess_calls(self) -> None:
        with (
            mock.patch.object(
                socket,
                'create_connection',
                side_effect=AssertionError('network call forbidden'),
            ),
            mock.patch.object(
                subprocess,
                'run',
                side_effect=AssertionError('subprocess call forbidden'),
            ),
            mock.patch.object(
                subprocess,
                'Popen',
                side_effect=AssertionError('subprocess call forbidden'),
            ),
        ):
            install_record.write_install_record(
                self.name,
                self.version,
                self.integrity,
            )
            record = install_record.read_install_record()
            self.assertIsNotNone(record)


if __name__ == '__main__':
    unittest.main()
