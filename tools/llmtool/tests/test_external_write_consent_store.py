"""External write consent store tests (Issue 2793).

The tests use a temporary HOME, synthetic 64-hex digests and the real
authorization check; no network, prompt or real credential is involved.
"""

import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest

from llmtool import external_write_authorization as authorization
from llmtool import external_write_consent_store as store
from llmtool.project_key import ProjectKeyError

PROJECT = 'example-project'
DIGEST = 'a' * 64
OTHER_DIGEST = 'b' * 64


def make_record(**changes):
    record = {
        'project_id': PROJECT,
        'trust_sha256': DIGEST,
        'operations': ['branch_push', 'issue_write'],
        'confirmed': True,
    }
    record.update(changes)
    return record


class ConsentStoreTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='llmtool-consent-')
        self.addCleanup(shutil.rmtree, self.home, True)
        self.config = Path(self.home) / '.config' / 'llmtool'
        self.config.mkdir(parents=True)
        self.env = {}

    def save(self, record=None):
        store.save(self.env, self.home, record if record is not None
                   else make_record())

    def path(self, project_key=PROJECT):
        return self.config / store.CONSENT_DIRECTORY / (project_key + '.json')

    def assert_store_refused(self):
        with self.assertRaises(store.ConsentStoreError) as caught:
            store.load(self.env, self.home, PROJECT)
        self.assertEqual(caught.exception.code, store.CONSENT_STORE_INVALID)
        self.assertEqual(str(caught.exception), store.CONSENT_STORE_INVALID)
        with self.assertRaises(store.ConsentStoreError):
            store.allowed(self.env, self.home, PROJECT, DIGEST, 'branch_push')

    def test_save_load_and_replace_use_owner_only_paths(self):
        record = make_record()
        self.save(record)
        self.assertEqual(store.load(self.env, self.home, PROJECT), record)
        directory = self.path().parent
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.path().stat().st_mode), 0o600)

        replacement = make_record(trust_sha256=OTHER_DIGEST,
                                  operations=['merge'])
        self.save(replacement)
        self.assertEqual(store.load(self.env, self.home, PROJECT), replacement)
        self.assertEqual([item.name for item in directory.iterdir()],
                         [PROJECT + '.json'])

    def test_load_returns_none_when_nothing_is_stored(self):
        self.assertIsNone(store.load(self.env, self.home, PROJECT))
        self.assertFalse(self.config.joinpath(store.CONSENT_DIRECTORY).exists())

    def test_save_creates_missing_configuration_directories(self):
        shutil.rmtree(Path(self.home) / '.config')
        self.assertFalse(self.config.exists())

        self.save()

        self.assertEqual(store.load(self.env, self.home, PROJECT), make_record())
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.path().parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.path().stat().st_mode), 0o600)

    def test_revoke_removes_and_is_noop_when_absent(self):
        store.revoke(self.env, self.home, PROJECT)
        self.save()
        self.assertTrue(self.path().is_file())
        store.revoke(self.env, self.home, PROJECT)
        self.assertFalse(self.path().exists())
        self.assertIsNone(store.load(self.env, self.home, PROJECT))
        store.revoke(self.env, self.home, PROJECT)

    def test_allowed_returns_the_authorization_result_unchanged(self):
        self.assertEqual(
            store.allowed(self.env, self.home, PROJECT, DIGEST, 'branch_push'),
            authorization.check_external_write(
                None, PROJECT, DIGEST, 'branch_push'))

        record = make_record()
        self.save(record)
        for trust, operation in ((DIGEST, 'branch_push'),
                                 (OTHER_DIGEST, 'branch_push'),
                                 (DIGEST, 'merge')):
            with self.subTest(trust=trust, operation=operation):
                self.assertEqual(
                    store.allowed(self.env, self.home, PROJECT,
                                  trust, operation),
                    authorization.check_external_write(
                        record, PROJECT, trust, operation))

        self.assertEqual(
            store.allowed(self.env, self.home, PROJECT, DIGEST, 'branch_push'),
            authorization.RESULT_ALLOWED)
        self.assertEqual(
            store.allowed(self.env, self.home, PROJECT,
                          OTHER_DIGEST, 'branch_push'),
            authorization.REFUSE_TRUST_MISMATCH)

    def test_save_refuses_malformed_unconfirmed_and_wrongly_shaped_records(self):
        cases = (
            None,
            [],
            'record',
            {},
            make_record(operations=[]),
            make_record(operations='branch_push'),
            make_record(operations=['not-an-operation']),
            make_record(confirmed=False),
            make_record(confirmed=1),
            make_record(trust_sha256='F' * 64),
            make_record(trust_sha256='a' * 63),
            make_record(project_id=7),
            make_record(project_id='Not-A-Key'),
            {key: value for key, value in make_record().items()
             if key != 'confirmed'},
            dict(make_record(), extra=True),
        )
        for record in cases:
            with self.subTest(record=record):
                with self.assertRaises((store.ConsentStoreError,
                                        ProjectKeyError)) as caught:
                    store.save(self.env, self.home, record)
                self.assertNotIn('F' * 64, str(caught.exception))
                self.assertNotIn('Not-A-Key', str(caught.exception))
        self.assertFalse(self.config.joinpath(store.CONSENT_DIRECTORY).exists())

    def test_load_refuses_unsafe_or_malformed_stored_files(self):
        self.save()
        path = self.path()
        valid_raw = path.read_bytes()

        path.write_bytes(b'not json')
        path.chmod(0o600)
        self.assert_store_refused()

        path.write_bytes(json.dumps(make_record(confirmed=False)).encode('utf-8'))
        path.chmod(0o600)
        self.assert_store_refused()

        path.write_bytes(b'{' + b'a' * (store.MAX_CONSENT_BYTES + 1))
        path.chmod(0o600)
        self.assert_store_refused()

        if os.geteuid() != 0:
            path.write_bytes(valid_raw)
            path.chmod(0o000)
            try:
                self.assert_store_refused()
            finally:
                path.chmod(0o600)

        path.write_bytes(valid_raw)
        path.chmod(0o600)
        target = self.config / 'valid-record.json'
        target.write_bytes(valid_raw)
        target.chmod(0o600)
        path.unlink()
        os.symlink(target, path)
        self.assert_store_refused()

    def test_load_refuses_a_non_private_directory(self):
        self.save()
        directory = self.path().parent
        directory.chmod(0o755)
        self.assert_store_refused()

    def test_save_requires_an_owner_only_directory(self):
        self.save()
        directory = self.path().parent
        directory.chmod(0o755)
        with self.assertRaises(store.ConsentStoreError) as caught:
            self.save(make_record(operations=['merge']))
        self.assertEqual(caught.exception.code, store.CONSENT_STORE_INVALID)
        self.assertEqual(json.loads(self.path().read_bytes()), make_record())

    def test_consent_directory_follows_the_user_config_directory(self):
        config = Path(self.home) / 'custom-config'
        config.mkdir()
        env = {'XDG_CONFIG_HOME': str(config)}
        store.save(env, self.home, make_record())
        expected = config / 'llmtool' / store.CONSENT_DIRECTORY / (PROJECT + '.json')
        self.assertTrue(expected.is_file())
        self.assertEqual(store.load(env, self.home, PROJECT), make_record())


if __name__ == '__main__':
    unittest.main()
