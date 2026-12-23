"""Optional remote_checks section of the user-config plan (#2793).

Every fixture value is synthetic; no test uses a credential-shaped string.
Temporary directories only; no network or process is started, and the reader
is given explicit paths so no process HOME is changed.
"""

import json
from pathlib import Path
import shutil
import stat
import tempfile
import unittest

from llmtool import place_catalogue
from llmtool import remote_check_setting as rcs
from llmtool import user_config_apply as uca
from llmtool import user_config_places_plan as ucpp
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


def places_document(place_id='build-one'):
    return {'places': [{
        'id': place_id,
        'kind': 'ssh',
        'host': 'build.example',
        'user': 'runner',
        'repo_path': '/srv/other-repository',
        'python': '/usr/bin/python3',
        'capacity': 2,
        'routes': {'claude': {
            'executable': '/usr/local/bin/claude',
            'signin': '/srv/signin-alpha',
            'confinement': 'place',
        }},
    }]}


def ci_places_document():
    return {'places': [{
        'id': 'ci-one',
        'kind': 'ci',
        'workflow': '.github/workflows/tests.yml',
    }]}


def remote_checks_document(place_id='build-one',
                           repo_path='/srv/example-project'):
    return {PROJECT: {'place_id': place_id, 'repo_path': repo_path}}


def encode(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


def snapshot(root):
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


class RemoteChecksPlanTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-remote-checks-')
        self.addCleanup(shutil.rmtree, temp, True)
        self.home = Path(temp).resolve()
        self.config_dir = self.home / '.config' / 'llmtool'
        self.config_dir.mkdir(parents=True)
        self.config_dir.chmod(0o700)
        outside = tempfile.mkdtemp(
            prefix='llmtool-user-config-remote-checks-out-')
        self.addCleanup(shutil.rmtree, outside, True)
        self.outside = Path(outside).resolve()

    def plan(self, document, env=None):
        return ucp.build_user_config_plan(
            encode(document), env={} if env is None else env,
            home=str(self.home))

    def apply(self, document, digest, env=None):
        return uca.apply_user_config_plan(
            encode(document), digest, env={} if env is None else env,
            home=str(self.home))

    def read_setting(self, project=PROJECT):
        return rcs.read_remote_check_setting(
            project,
            path=self.config_dir / rcs.SETTING_NAME,
            catalogue_path=self.config_dir / ucp.PLACES_FILE)

    def write_places(self, raw, mode=0o600):
        path = self.config_dir / ucp.PLACES_FILE
        path.write_bytes(raw)
        path.chmod(mode)
        return path

    def both_input(self):
        document = base_input()
        document['places'] = places_document()
        document['remote_checks'] = remote_checks_document()
        return document

    def test_plan_and_apply_write_remote_checks_and_real_reader_finds_host(self):
        document = self.both_input()
        before = snapshot(self.home)
        plan = self.plan(document)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(
            tuple(item.name for item in plan.files),
            ucp.PLANNED_FILES + (ucp.PLACES_FILE, ucp.REMOTE_CHECKS_FILE))
        places, remote = plan.files[2], plan.files[3]
        self.assertEqual((places.state, places.action), ('absent', 'create'))
        self.assertEqual((remote.state, remote.action), ('absent', 'create'))
        self.assertEqual(json.loads(remote.planned_bytes.decode('utf-8')),
                         document['remote_checks'])
        self.assertIn('file=remote-checks.json state=absent action=create',
                      plan.text)

        result = self.apply(document, plan.plan_digest)
        self.assertEqual(tuple(item.name for item in result.files),
                         ucp.PLANNED_FILES + (ucp.PLACES_FILE,
                                              ucp.REMOTE_CHECKS_FILE))
        self.assertEqual(tuple(item.action for item in result.files),
                         ('created', 'created', 'created', 'created'))
        written = self.config_dir / ucp.REMOTE_CHECKS_FILE
        self.assertEqual(written.read_bytes(), remote.planned_bytes)
        self.assertEqual(stat.S_IMODE(written.stat().st_mode), 0o600)
        self.assertFalse(
            (self.config_dir / place_catalogue.PLACE_HISTORY_NAME).exists())
        found = self.read_setting()
        self.assertEqual(found, {
            'ok': True,
            'code': rcs.REMOTE_CHECK_SETTING_FOUND,
            'place': {'id': 'build-one', 'user': 'runner',
                      'host': 'build.example'},
            'repo_path': '/srv/example-project',
        })

    def test_present_file_is_kept_or_replaced_and_reader_accepts_it(self):
        document = self.both_input()
        plan = self.plan(document)
        self.apply(document, plan.plan_digest)
        before = snapshot(self.home)
        again = self.plan(document)
        self.assertEqual([item.action for item in again.files],
                         ['keep', 'keep', 'keep', 'keep'])
        result = self.apply(document, again.plan_digest)
        self.assertEqual([item.action for item in result.files],
                         ['kept', 'kept', 'kept', 'kept'])
        self.assertEqual(snapshot(self.home), before)

        changed = self.both_input()
        changed['remote_checks'] = remote_checks_document(
            repo_path='/srv/other-project')
        updated = self.plan(changed)
        self.assertEqual(updated.files[2].action, 'keep')
        self.assertEqual(updated.files[3].action, 'update')
        result = self.apply(changed, updated.plan_digest)
        self.assertEqual(result.files[3].action, 'updated')
        written = self.config_dir / ucp.REMOTE_CHECKS_FILE
        self.assertEqual(written.read_bytes(),
                         updated.files[3].planned_bytes)
        self.assertEqual(stat.S_IMODE(written.stat().st_mode), 0o600)
        found = self.read_setting()
        self.assertEqual(found['code'], rcs.REMOTE_CHECK_SETTING_FOUND)
        self.assertEqual(found['repo_path'], '/srv/other-project')

    def test_section_with_present_catalogue_reads_it_without_writing(self):
        places_raw = encode(places_document())
        places = self.write_places(places_raw)
        document = base_input()
        document['remote_checks'] = remote_checks_document()
        before = snapshot(self.home)
        plan = self.plan(document)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(
            tuple(item.name for item in plan.files),
            ucp.PLANNED_FILES + (ucp.REMOTE_CHECKS_FILE,))
        self.assertEqual(plan.files[2].action, 'create')
        self.assertFalse(
            (self.config_dir / place_catalogue.PLACE_HISTORY_NAME).exists())

        result = self.apply(document, plan.plan_digest)
        self.assertEqual(result.files[2].action, 'created')
        self.assertEqual(places.read_bytes(), places_raw)
        self.assertEqual(stat.S_IMODE(places.stat().st_mode), 0o600)
        self.assertEqual(self.read_setting()['code'],
                         rcs.REMOTE_CHECK_SETTING_FOUND)

    def test_refusals_carry_setting_codes_and_write_nothing(self):
        cases = (
            ('shape-invalid', lambda d: d.update(remote_checks=[]),
             rcs.REMOTE_CHECK_SETTING_SHAPE_INVALID),
            ('project-key-invalid', lambda d: d.update(remote_checks={
                'Bad_Project': {'place_id': 'build-one',
                                'repo_path': '/srv/example-project'}}),
             rcs.REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID),
            ('repo-path-invalid', lambda d: d.update(remote_checks={
                PROJECT: {'place_id': 'build-one',
                          'repo_path': '/srv/../wrong'}}),
             rcs.REMOTE_CHECK_SETTING_REPO_PATH_INVALID),
            ('place-unknown', lambda d: d.update(remote_checks=
                remote_checks_document(place_id='missing-one')),
             rcs.REMOTE_CHECK_SETTING_PLACE_UNKNOWN),
            ('place-kind-invalid', lambda d: (
                d.update(places=ci_places_document()),
                d.update(remote_checks=remote_checks_document(
                    place_id='ci-one'))),
             rcs.REMOTE_CHECK_SETTING_PLACE_KIND_INVALID),
        )
        for label, change, code in cases:
            with self.subTest(label=label):
                document = self.both_input()
                change(document)
                before = snapshot(self.home)
                with self.assertRaises(ucp.UserConfigPlanError) as caught:
                    self.plan(document)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(snapshot(self.home), before)
                with self.assertRaises(ucp.UserConfigPlanError) as caught:
                    self.apply(document, '0' * 64)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(snapshot(self.home), before)

    def test_missing_or_refused_present_catalogue_refuses_and_writes_nothing(self):
        document = base_input()
        document['remote_checks'] = remote_checks_document()
        before = snapshot(self.home)
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            self.plan(document)
        self.assertEqual(caught.exception.code,
                         rcs.REMOTE_CHECK_SETTING_CATALOGUE_MISSING)
        self.assertEqual(snapshot(self.home), before)

        self.write_places(b'[]')
        before = snapshot(self.home)
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            self.plan(document)
        self.assertEqual(caught.exception.code,
                         rcs.REMOTE_CHECK_SETTING_CATALOGUE_REFUSED)
        self.assertEqual(snapshot(self.home), before)

    def test_public_planned_check_judges_bytes_and_writes_nothing(self):
        places = self.write_places(encode(places_document()))
        catalogue = place_catalogue.check_catalogue_readonly(places)
        missing = place_catalogue.check_catalogue_readonly(
            str(self.config_dir / 'absent-places.json'))
        before = snapshot(self.home)

        good = rcs.check_planned_remote_checks(
            encode(remote_checks_document()), catalogue)
        self.assertEqual(good['code'], rcs.REMOTE_CHECK_SETTING_OK)
        self.assertEqual(good['entries'][PROJECT]['repo_path'],
                         '/srv/example-project')

        valid_object = encode(remote_checks_document())
        cases = (
            (b'{', catalogue, rcs.REMOTE_CHECK_SETTING_JSON_INVALID),
            (b'{"example-project": {"place_id": "build-one", '
             b'"repo_path": "/srv/a"}, "example-project": '
             b'{"place_id": "build-one", "repo_path": "/srv/b"}}',
             catalogue, rcs.REMOTE_CHECK_SETTING_KEY_REPEATED),
            (b'[]', catalogue, rcs.REMOTE_CHECK_SETTING_SHAPE_INVALID),
            (b'{"Bad_Project": {"place_id": "build-one", '
             b'"repo_path": "/srv/a"}}', catalogue,
             rcs.REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID),
            (valid_object + b' ' * rcs.MAX_SETTING_BYTES,
             catalogue, rcs.REMOTE_CHECK_SETTING_TOO_LARGE),
            (encode(remote_checks_document(place_id='missing-one')),
             catalogue, rcs.REMOTE_CHECK_SETTING_PLACE_UNKNOWN),
            (valid_object, missing,
             rcs.REMOTE_CHECK_SETTING_CATALOGUE_MISSING),
            (b'{}', missing, rcs.REMOTE_CHECK_SETTING_OK),
        )
        for raw, result_catalogue, code in cases:
            with self.subTest(code=code, raw=raw[:40]):
                result = rcs.check_planned_remote_checks(
                    raw, result_catalogue)
                self.assertEqual(result['code'], code)
                self.assertEqual(result['ok'], code in (
                    rcs.REMOTE_CHECK_SETTING_OK,))
        self.assertEqual(snapshot(self.home), before)

    def test_other_xdg_directory_with_section_refuses(self):
        document = self.both_input()
        env = {'XDG_CONFIG_HOME': str(self.outside)}
        before = snapshot(self.home)
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            self.plan(document, env=env)
        self.assertEqual(
            caught.exception.code,
            ucpp.USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH)
        self.assertEqual(caught.exception.code,
                         'USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH')
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_without_section_the_file_and_digest_are_as_before(self):
        remote = self.config_dir / ucp.REMOTE_CHECKS_FILE
        remote.write_bytes(b'{"untouched": "remote-checks"}')
        remote.chmod(0o600)
        document = base_input()
        before = snapshot(self.home)
        first = self.plan(document)
        self.assertEqual(tuple(item.name for item in first.files),
                         ucp.PLANNED_FILES)
        self.assertEqual(ucpp.plan_extra_files(str(self.config_dir),
                                               document), ())
        self.assertNotIn('remote-checks.json', first.text)
        self.assertEqual(snapshot(self.home), before)

        remote.write_bytes(b'{"other": "content"}')
        remote.chmod(0o644)
        second = self.plan(document)
        self.assertEqual(second.files, first.files)
        self.assertEqual(second.plan_digest, first.plan_digest)
        self.assertEqual(remote.read_bytes(), b'{"other": "content"}')
        self.assertEqual(stat.S_IMODE(remote.stat().st_mode), 0o644)

    def test_places_alone_accepted_when_present_remote_names_old_place(self):
        remote = self.config_dir / ucp.REMOTE_CHECKS_FILE
        old_raw = encode(remote_checks_document(place_id='old-place'))
        remote.write_bytes(old_raw)
        remote.chmod(0o600)
        document = base_input()
        document['places'] = places_document()
        before = snapshot(self.home)
        plan = self.plan(document)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(
            tuple(item.name for item in plan.files),
            ucp.PLANNED_FILES + (ucp.PLACES_FILE,))
        result = self.apply(document, plan.plan_digest)
        self.assertEqual(result.files[2].action, 'created')
        self.assertEqual(remote.read_bytes(), old_raw)
        self.assertEqual(stat.S_IMODE(remote.stat().st_mode), 0o600)


if __name__ == '__main__':
    unittest.main()
