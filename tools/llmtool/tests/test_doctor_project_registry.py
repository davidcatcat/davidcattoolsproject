"""Tests for the project_registry component in `llmtool doctor --json`."""

import hashlib
import io
import json
import os
import re
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from llmtool import cli, doctor, project_listing


def _trust(project_id, slug, target_branch):
    return {
        'schema_version': 1,
        'project_id': project_id,
        'repository_identity': {'host': 'github.com', 'repository_id': 1},
        'root_identity': {
            'canonical_root': {'device': 1, 'inode': 1},
            'git_dir': {'device': 1, 'inode': 2},
        },
        'canonical_root': f'/synthetic/{project_id}/canonical-marker',
        'workspace_root': f'/synthetic/{project_id}/workspace-marker',
        'tasks_root': f'/synthetic/{project_id}/tasks-marker',
        'repository': {
            'slug': slug,
            'allowed_origins': [f'https://github.com/{slug}.git'],
        },
        'target_branch': target_branch,
        'github_identity': {'login': 'synthetic-user-marker', 'user_id': 1},
        'permissions': {
            'worktree_write': False,
            'branch_push': False,
            'pull_request_write': False,
            'issue_write': False,
            'merge': False,
        },
        'ci_trust': None,
        'checks': [],
        'tools': {'git': None, 'gh_path': None, 'lsof': None},
    }


def _raw(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


def _snapshot(path):
    result = {}
    for item in [path, *path.rglob('*')]:
        info = item.lstat()
        raw = (item.read_bytes() if stat.S_ISREG(info.st_mode) else
               os.readlink(item) if stat.S_ISLNK(info.st_mode) else None)
        result[str(item.relative_to(path))] = (
            info.st_mode, info.st_uid, info.st_ino,
            info.st_mtime_ns, info.st_ctime_ns, info.st_nlink, raw,
        )
    return result


class DoctorProjectRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.home = self.base / 'home'
        self.project = self.base / 'project'
        self.state = self.base / 'state'
        self.home.mkdir(mode=0o755)
        self.project.mkdir(mode=0o755)
        self.config_dir = self.home / '.config' / 'llmtool'
        self.config_dir.mkdir(parents=True)
        (self.home / '.config').chmod(0o755)
        self.config_dir.chmod(0o700)
        (self.config_dir / 'config.yaml').write_text(
            'providers:\n  default:\n    type: codex-cli\n',
            encoding='utf-8',
        )

    def _write_registry(self, payload):
        path = self.config_dir / 'registry.json'
        path.write_bytes(payload)
        path.chmod(0o600)
        return path

    def _write_project_trust(self, key, payload):
        projects_dir = self.config_dir / 'projects'
        projects_dir.mkdir(exist_ok=True)
        projects_dir.chmod(0o700)
        project_dir = projects_dir / key
        project_dir.mkdir(exist_ok=True)
        project_dir.chmod(0o700)
        trust_path = project_dir / 'trust.json'
        trust_path.write_bytes(payload)
        trust_path.chmod(0o600)
        return trust_path

    def _invoke_json(self):
        out = io.StringIO()
        err = io.StringIO()
        # Pin diagnostics state under the temporary base; never fall back to the
        # default ~/.local/state/llmtool location.
        env = {'LLMTOOL_HOME': str(self.state)}
        gh_skipped = doctor._component('gh', 'GH_CLI_MISSING', 'SKIPPED', {'available': False})
        with patch('llmtool.config.Path.home', return_value=self.home), \
                patch('llmtool.config.Path.cwd', return_value=self.project), \
                patch('llmtool.doctor.Path.home', return_value=self.home), \
                patch('llmtool.doctor._check_gh', return_value=gh_skipped), \
                patch.dict(os.environ, env, clear=True), \
                redirect_stdout(out), redirect_stderr(err):
            status = cli.main(['doctor', '--json'])
        self.assertEqual((status, err.getvalue()), (0, ''))
        return json.loads(out.getvalue())

    def test_no_registry_is_skipped_not_pass_or_fail(self):
        before = _snapshot(self.home)
        with patch('llmtool.doctor.Path.home', return_value=self.home):
            component = doctor._check_project_registry()
        self.assertEqual(component['name'], 'project_registry')
        self.assertEqual(component['status'], 'SKIPPED')
        self.assertNotIn(component['status'], ('PASS', 'FAIL'))
        self.assertEqual(component['code'], 'PROJECT_REGISTRY_ABSENT')
        self.assertEqual(_snapshot(self.home), before)

        before_json = _snapshot(self.base)
        payload = self._invoke_json()
        self.assertEqual(_snapshot(self.base), before_json)
        self.assertFalse((self.base / '.local').exists())
        by_name = {item['name']: item for item in payload['components']}
        self.assertEqual(by_name['project_registry']['status'], 'SKIPPED')
        self.assertEqual(
            sum(payload['summary'].values()),
            len(payload['components']),
        )

    def test_missing_registry_with_projects_dir_entries_fails(self):
        self._write_project_trust('alpha', b'{}')
        with patch('llmtool.doctor.Path.home', return_value=self.home):
            component = doctor._check_project_registry()
        self.assertEqual(component['name'], 'project_registry')
        self.assertEqual(component['status'], 'FAIL')
        self.assertEqual(component['code'], 'PROJECT_REGISTRY_MISSING')

    def test_valid_registry_with_two_projects_passes_and_hides_content(self):
        alpha_raw = _raw(_trust('alpha', 'example/alpha-slug', 'main'))
        beta_raw = _raw(_trust('beta', 'example/beta-slug', 'release-1'))
        registry_raw = _raw({
            'schema_version': 1,
            'projects': {
                'beta': {'trust_sha256': hashlib.sha256(beta_raw).hexdigest()},
                'alpha': {'trust_sha256': hashlib.sha256(alpha_raw).hexdigest()},
            },
            'legacy_migration': None,
        })
        self._write_registry(registry_raw)
        self._write_project_trust('alpha', alpha_raw)
        self._write_project_trust('beta', beta_raw)

        before = _snapshot(self.home)
        payload = self._invoke_json()
        self.assertEqual(_snapshot(self.home), before)

        by_name = {item['name']: item for item in payload['components']}
        entry = by_name['project_registry']
        self.assertEqual(entry['status'], 'PASS')
        self.assertEqual(entry['code'], 'PROJECT_REGISTRY_OK')
        undeclared = {'data_class': None, 'allowed_providers': []}
        self.assertEqual(entry['details'], {
            'projects': {'alpha': 'OK', 'beta': 'OK'},
            'declarations': {'alpha': undeclared, 'beta': undeclared},
        })

        serialized = json.dumps(entry)
        for forbidden in (
            str(self.home),
            'example/alpha-slug',
            'example/beta-slug',
            'release-1',
            'canonical-marker',
            'workspace-marker',
            'tasks-marker',
            'synthetic-user-marker',
        ):
            self.assertNotIn(forbidden, serialized)

    def test_one_invalid_project_among_valid_ones_fails_without_hiding_others(self):
        alpha_raw = _raw(_trust('alpha', 'example/alpha', 'main'))
        beta_raw = b'{malformed'
        gamma_raw = _raw(_trust('gamma', 'example/gamma', 'main'))
        delta_raw = _raw(_trust('delta', 'example/delta', 'main'))
        epsilon_raw = _raw(_trust('epsilon', 'example/epsilon', 'main'))

        registry_doc = {
            'schema_version': 1,
            'projects': {
                'alpha': {'trust_sha256': hashlib.sha256(alpha_raw).hexdigest()},
                'beta': {'trust_sha256': hashlib.sha256(beta_raw).hexdigest()},
                'gamma': {'trust_sha256': hashlib.sha256(gamma_raw).hexdigest()},
                'delta': {'trust_sha256': hashlib.sha256(b'other').hexdigest()},
                'epsilon': {'trust_sha256': hashlib.sha256(epsilon_raw).hexdigest()},
            },
            'legacy_migration': None,
        }
        self._write_registry(_raw(registry_doc))
        self._write_project_trust('alpha', alpha_raw)
        self._write_project_trust('beta', beta_raw)
        self._write_project_trust('gamma', gamma_raw)
        self._write_project_trust('delta', delta_raw)
        epsilon_path = self._write_project_trust('epsilon', epsilon_raw)
        epsilon_path.chmod(0o620)

        payload = self._invoke_json()
        self.assertEqual(payload['overall'], 'not-ready')
        self.assertGreaterEqual(payload['summary']['fail'], 1)
        by_name = {item['name']: item for item in payload['components']}
        entry = by_name['project_registry']
        self.assertEqual(entry['status'], 'FAIL')
        self.assertEqual(entry['code'], 'PROJECT_REGISTRY_PROJECTS_INVALID')
        undeclared = {'data_class': None, 'allowed_providers': []}
        self.assertEqual(
            entry['details'],
            {
                'projects': {
                    'alpha': project_listing.OK,
                    'beta': project_listing.TRUST_MALFORMED,
                    'gamma': project_listing.OK,
                    'delta': 'PROJECT_TRUST_DIGEST_MISMATCH',
                    'epsilon': 'TRUST_FILE_NOT_PRIVATE',
                },
                'declarations': {'alpha': undeclared, 'gamma': undeclared},
            },
        )
        # Details carry only project keys, statuses and fixed codes, plus
        # the declaration of each OK project.
        self.assertEqual(set(entry['details']), {'projects', 'declarations'})
        for key, value in entry['details']['projects'].items():
            self.assertIn(key, registry_doc['projects'])
            self.assertRegex(value, re.compile(r'^[A-Z0-9_]+$'))

    def test_unreadable_or_malformed_registry_fails_with_fixed_code(self):
        cases = (
            ('malformed_json', b'{bad-json', 0o600, 'TRUST_MALFORMED'),
            (
                'invalid_schema',
                _raw({'schema_version': 2, 'projects': {}, 'legacy_migration': None}),
                0o600,
                'PROJECT_REGISTRY_INVALID',
            ),
            (
                'wrong_permissions',
                _raw({'schema_version': 1, 'projects': {}, 'legacy_migration': None}),
                0o620,
                'TRUST_FILE_NOT_PRIVATE',
            ),
        )
        for label, content, mode, expected_code in cases:
            with self.subTest(case=label):
                path = self._write_registry(content)
                path.chmod(mode)
                payload = self._invoke_json()
                self.assertEqual(payload['overall'], 'not-ready')
                by_name = {item['name']: item for item in payload['components']}
                entry = by_name['project_registry']
                self.assertEqual(entry['status'], 'FAIL')
                self.assertEqual(entry['code'], expected_code)
                self.assertNotIn('details', entry)
                self.assertNotIn(str(self.home), json.dumps(entry))


if __name__ == '__main__':
    unittest.main()
