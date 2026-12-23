"""Places, deployment and remote-checks files need mode 0600 (#2793).

Every fixture value is synthetic; no test uses a credential-shaped string.
Temporary directories only; no network or process is started.
"""

import json
from pathlib import Path
import shutil
import stat
import tempfile
import unittest

from llmtool import deployment_setting
from llmtool import place_catalogue
from llmtool import remote_check_setting as rcs
from llmtool import user_config_apply as uca
from llmtool import user_config_plan as ucp

REPOSITORY = {'slug': 'example/synthetic', 'dispatch_issue': 7,
              'dispatch_evidence_pr': 8}
EVIDENCE = 'https://github.com/example/synthetic/issues/7'
DECIDED_AT = '2026-01-01'
AGY_MODEL = 'gemini-synthetic-model'
PROJECT = 'example-project'


def base_input():
    return {
        'schema_version': 1,
        'repository': dict(REPOSITORY),
        'policy': {'evidence_ref': EVIDENCE, 'decided_at': DECIDED_AT},
        'developer_routes': {
            'agy': {'default_model': AGY_MODEL, 'default_effort': 'low'},
        },
    }


def places_document():
    return {'places': [{
        'id': 'run-1',
        'kind': 'ssh',
        'host': 'build.example',
        'user': 'runner',
        'repo_path': '/srv/repo',
        'python': '/usr/bin/python3',
        'capacity': 2,
        'routes': {'claude': {
            'executable': '/usr/local/bin/claude',
            'signin': '/srv/claude/acct-alpha',
            'confinement': 'place',
        }},
    }]}


def deployment_document():
    return {
        'roles': {'claude-developer': {
            'places': ['run-1'], 'commands': {'run-1': 'on'}}},
        'tests': {'in_run': ['run-1']},
    }


def remote_checks_document():
    return {PROJECT: {'place_id': 'run-1',
                      'repo_path': '/srv/example-project'}}


def encode(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


class FileModePlanTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-file-mode-')
        self.addCleanup(shutil.rmtree, temp, True)
        self.home = Path(temp).resolve()
        self.config_dir = self.home / '.config' / 'llmtool'
        self.config_dir.mkdir(parents=True)
        self.config_dir.chmod(0o700)

    def plan(self, document):
        return ucp.build_user_config_plan(
            encode(document), env={}, home=str(self.home))

    def apply(self, document, digest):
        return uca.apply_user_config_plan(
            encode(document), digest, env={}, home=str(self.home))

    def item(self, plan_or_result, name):
        return next(item for item in plan_or_result.files
                    if item.name == name)

    def snapshot(self, root):
        found = {}
        root = Path(root)
        if not root.exists():
            return found
        for path in sorted(root.rglob('*')):
            info = path.lstat()
            relative = str(path.relative_to(root))
            if stat.S_ISREG(info.st_mode):
                found[relative] = ('file', stat.S_IMODE(info.st_mode),
                                   path.read_bytes())
            elif stat.S_ISDIR(info.st_mode):
                found[relative] = ('dir', stat.S_IMODE(info.st_mode))
            else:
                found[relative] = ('other', info.st_mode)
        return found

    def file_state(self, path):
        info = path.lstat()
        return (stat.S_IMODE(info.st_mode), info.st_ino, info.st_mtime_ns,
                info.st_ctime_ns, path.read_bytes())

    def assert_mode_lifecycle(self, document, name, reader, ok_code,
                              wrong_code, companions=()):
        first = self.plan(document)
        self.assertEqual(self.item(first, name).action, 'create')
        self.apply(document, first.plan_digest)
        target = self.config_dir / name
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(reader()['code'], ok_code)

        target.chmod(0o644)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        before = reader()
        self.assertFalse(before['ok'])
        self.assertEqual(before['code'], wrong_code)

        home_before = self.snapshot(self.home)
        planned = self.plan(document)
        update = self.item(planned, name)
        self.assertEqual((update.state, update.action),
                         ('present', 'update'))
        for companion in companions:
            self.assertEqual(self.item(planned, companion).action, 'keep')
        self.assertEqual(self.snapshot(self.home), home_before)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)

        result = self.apply(document, planned.plan_digest)
        self.assertEqual(self.item(result, name).action, 'updated')
        self.assertEqual(target.read_bytes(), update.planned_bytes)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        after = reader()
        self.assertTrue(after['ok'])
        self.assertEqual(after['code'], ok_code)

        second = self.plan(document)
        keep = self.item(second, name)
        self.assertEqual((keep.state, keep.action), ('present', 'keep'))
        kept_state = self.file_state(target)
        kept = self.apply(document, second.plan_digest)
        self.assertEqual(self.item(kept, name).action, 'kept')
        self.assertEqual(self.file_state(target), kept_state)

    def test_places_wrong_mode_is_updated_then_kept(self):
        document = base_input()
        document['places'] = places_document()
        self.assert_mode_lifecycle(
            document, ucp.PLACES_FILE,
            lambda: place_catalogue.read_place_catalogue(
                self.config_dir / ucp.PLACES_FILE),
            place_catalogue.PLACE_CATALOGUE_OK,
            place_catalogue.PLACE_CATALOGUE_MODE_INVALID)

    def test_deployment_wrong_mode_is_updated_then_kept(self):
        document = base_input()
        document['places'] = places_document()
        document['deployment'] = deployment_document()
        self.assert_mode_lifecycle(
            document, ucp.DEPLOYMENT_FILE,
            lambda: deployment_setting.read_deployment_setting(
                self.config_dir / ucp.DEPLOYMENT_FILE,
                catalogue_path=self.config_dir / ucp.PLACES_FILE),
            'DEPLOYMENT_OK', 'DEPLOYMENT_MODE_INVALID',
            companions=(ucp.PLACES_FILE,))

    def test_remote_checks_wrong_mode_is_updated_then_kept(self):
        document = base_input()
        document['places'] = places_document()
        document['remote_checks'] = remote_checks_document()
        self.assert_mode_lifecycle(
            document, ucp.REMOTE_CHECKS_FILE,
            lambda: rcs.read_remote_check_setting(
                PROJECT, path=self.config_dir / ucp.REMOTE_CHECKS_FILE,
                catalogue_path=self.config_dir / ucp.PLACES_FILE),
            rcs.REMOTE_CHECK_SETTING_FOUND,
            rcs.REMOTE_CHECK_SETTING_MODE_INVALID,
            companions=(ucp.PLACES_FILE,))


if __name__ == '__main__':
    unittest.main()
