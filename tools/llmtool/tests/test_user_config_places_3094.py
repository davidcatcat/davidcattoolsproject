"""Optional places and deployment sections of the user-config plan (#3094).

Every fixture value is synthetic; no test uses a credential-shaped string.
Temporary directories only; no network or process is started.
"""

import json
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import deployment_setting
from llmtool import place_catalogue
from llmtool import project_atomic_write
from llmtool import user_config_apply as uca
from llmtool import user_config_plan as ucp

REPOSITORY = {'slug': 'example/synthetic', 'dispatch_issue': 7,
              'dispatch_evidence_pr': 8}
EVIDENCE = 'https://github.com/example/synthetic/issues/7'
DECIDED_AT = '2026-01-01'
AGY_MODEL = 'gemini-synthetic-model'


def base_input():
    return {
        'schema_version': 1,
        'repository': dict(REPOSITORY),
        'policy': {'evidence_ref': EVIDENCE, 'decided_at': DECIDED_AT},
        'developer_routes': {
            'agy': {'default_model': AGY_MODEL, 'default_effort': 'low'},
        },
    }


def places_document(host='build.example'):
    return {'places': [{
        'id': 'run-1',
        'kind': 'ssh',
        'host': host,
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


class PlacesPlanTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-places-')
        self.addCleanup(shutil.rmtree, temp, True)
        self.home = Path(temp).resolve()
        self.config_dir = self.home / '.config' / 'llmtool'
        self.outside = Path(tempfile.mkdtemp(
            prefix='llmtool-user-config-places-out-')).resolve()
        self.addCleanup(shutil.rmtree, self.outside, True)
        self.config_dir.mkdir(parents=True)
        self.config_dir.chmod(0o700)

    def plan(self, document):
        return ucp.build_user_config_plan(
            encode(document), env={}, home=str(self.home))

    def apply(self, document, digest):
        return uca.apply_user_config_plan(
            encode(document), digest, env={}, home=str(self.home))

    def both_input(self):
        document = base_input()
        document['places'] = places_document()
        document['deployment'] = deployment_document()
        return document

    def test_plan_shows_both_files_apply_writes_and_readers_read_them(self):
        document = self.both_input()
        before = snapshot(self.home)
        plan = self.plan(document)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(
            tuple(item.name for item in plan.files),
            ucp.PLANNED_FILES + (ucp.PLACES_FILE, ucp.DEPLOYMENT_FILE))
        places, deployment = plan.files[2], plan.files[3]
        self.assertEqual((places.state, places.action), ('absent', 'create'))
        self.assertEqual((deployment.state, deployment.action),
                         ('absent', 'create'))
        self.assertEqual(json.loads(places.planned_bytes.decode('utf-8')),
                         document['places'])
        self.assertEqual(json.loads(deployment.planned_bytes.decode('utf-8')),
                         document['deployment'])

        result = self.apply(document, plan.plan_digest)
        self.assertEqual(
            tuple(item.name for item in result.files),
            ucp.PLANNED_FILES + (ucp.PLACES_FILE, ucp.DEPLOYMENT_FILE))
        self.assertEqual(tuple(item.action for item in result.files),
                         ('created', 'created', 'created', 'created'))
        self.assertEqual((self.config_dir / ucp.PLACES_FILE).read_bytes(),
                         places.planned_bytes)
        self.assertEqual((self.config_dir / ucp.DEPLOYMENT_FILE).read_bytes(),
                         deployment.planned_bytes)
        self.assertFalse(
            (self.config_dir / place_catalogue.PLACE_HISTORY_NAME).exists())
        catalogue = place_catalogue.read_place_catalogue(
            self.config_dir / ucp.PLACES_FILE)
        self.assertEqual(catalogue['code'], place_catalogue.PLACE_CATALOGUE_OK)
        setting = deployment_setting.read_deployment_setting(
            self.config_dir / ucp.DEPLOYMENT_FILE)
        self.assertEqual(setting['code'], 'DEPLOYMENT_OK')
        self.assertEqual(
            tuple(sorted(catalogue['places'])), ('run-1',))

    def test_apply_writes_catalogue_before_deployment(self):
        document = self.both_input()
        plan = self.plan(document)
        written = []
        real_write = project_atomic_write.write_project_file

        def recording(path, raw):
            written.append(Path(path).name)
            return real_write(path, raw)

        with mock.patch.object(project_atomic_write, 'write_project_file',
                               recording):
            self.apply(document, plan.plan_digest)
        self.assertLess(written.index(ucp.PLACES_FILE),
                        written.index(ucp.DEPLOYMENT_FILE))

    def test_present_same_content_is_kept_and_other_content_is_replaced(self):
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

        # Keep the bound place's endpoint; add an unrelated second place.
        changed = base_input()
        changed['places'] = places_document()
        changed['places']['places'].append({
            'id': 'local-2', 'kind': 'local', 'capacity': 1,
            'routes': {'codex': {
                'executable': '/usr/local/bin/codex',
                'signin': '/srv/codex', 'confinement': 'route'}}})
        changed['deployment'] = deployment_document()
        updated = self.plan(changed)
        self.assertEqual(updated.files[2].action, 'update')
        self.assertEqual(updated.files[3].action, 'keep')
        result = self.apply(changed, updated.plan_digest)
        self.assertEqual(result.files[2].action, 'updated')
        self.assertEqual(
            (self.config_dir / ucp.PLACES_FILE).read_bytes(),
            updated.files[2].planned_bytes)

    def test_invalid_sections_carry_the_files_own_codes_and_write_nothing(self):
        cases = (
            ('places-shape', lambda d: d.update(places=[]),
             place_catalogue.PLACE_CATALOGUE_SHAPE_INVALID),
            ('places-route', lambda d: d.update(
                places={'places': [dict(
                    places_document()['places'][0],
                    routes={'claude': {'executable': '/bin/x',
                                       'signin': '/srv/x',
                                       'confinement': 'neither'}})]}),
             place_catalogue.PLACE_CATALOGUE_ROUTE_INVALID),
            ('deployment-shape', lambda d: d.update(deployment=[]),
             'DEPLOYMENT_SHAPE_INVALID'),
            ('deployment-unknown-place', lambda d: d.update(
                deployment={'roles': {'pm': {'places': ['missing']}}}),
             'DEPLOYMENT_UNKNOWN_PLACE'),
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

    def test_rebinding_an_existing_place_id_is_refused_and_writes_nothing(self):
        document = self.both_input()
        plan = self.plan(document)
        self.apply(document, plan.plan_digest)
        place_catalogue.read_place_catalogue(
            self.config_dir / ucp.PLACES_FILE)
        rebound = self.both_input()
        rebound['places'] = places_document('other.example')
        before = snapshot(self.home)
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            self.plan(rebound)
        self.assertEqual(caught.exception.code,
                         place_catalogue.PLACE_CATALOGUE_ENDPOINT_CHANGED)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(
            (self.config_dir / ucp.PLACES_FILE).read_bytes(),
            plan.files[2].planned_bytes)

    def test_planning_never_writes_the_endpoint_binding_file(self):
        document = base_input()
        document['places'] = places_document()
        self.config_dir.rmdir()
        self.config_dir.parent.rmdir()
        shutil.rmtree(self.home)
        documents = (document, base_input())
        for current in documents:
            before = snapshot(self.home)
            with mock.patch.object(place_catalogue, '_bind_place_ids',
                                   side_effect=AssertionError('bind called')):
                self.plan(current)
            self.assertEqual(snapshot(self.home), before)

    def test_other_xdg_directory_with_section_refuses_and_writes_nothing(self):
        for section in ('places', 'deployment'):
            with self.subTest(section=section):
                document = base_input()
                if section == 'places':
                    document['places'] = places_document()
                else:
                    document['places'] = places_document()
                    document['deployment'] = deployment_document()
                env = {'XDG_CONFIG_HOME': str(self.outside)}
                before = snapshot(self.home)
                with self.assertRaises(ucp.UserConfigPlanError) as caught:
                    ucp.build_user_config_plan(
                        encode(document), env=env, home=str(self.home))
                self.assertTrue(caught.exception.code.endswith('DIR_MISMATCH'))
                self.assertEqual(snapshot(self.home), before)
                self.assertEqual(list(self.outside.iterdir()), [])

    def test_absent_sections_never_touch_their_files(self):
        places = self.config_dir / 'places.json'
        deployment = self.config_dir / 'deployment.json'
        places.write_bytes(b'{"untouched": "places"}')
        deployment.write_bytes(b'{"untouched": "deployment"}')
        places.chmod(0o644)
        deployment.chmod(0o644)
        before = snapshot(self.home)
        document = base_input()
        plan = self.plan(document)
        self.assertEqual(tuple(item.name for item in plan.files),
                         ucp.PLANNED_FILES)
        self.assertNotIn('places.json', plan.text)
        self.assertNotIn('deployment.json', plan.text)
        self.apply(document, plan.plan_digest)
        self.assertEqual(places.read_bytes(), b'{"untouched": "places"}')
        self.assertEqual(deployment.read_bytes(),
                         b'{"untouched": "deployment"}')
        self.assertNotEqual(snapshot(self.home), before)

    def test_deployment_only_uses_present_catalogue_and_writes_nothing(self):
        places = self.config_dir / 'places.json'
        places.write_bytes(json.dumps(places_document()).encode('utf-8'))
        places.chmod(0o600)
        document = base_input()
        document['deployment'] = deployment_document()
        before = snapshot(self.home)
        plan = self.plan(document)
        self.assertEqual(tuple(item.name for item in plan.files),
                         ucp.PLANNED_FILES + (ucp.DEPLOYMENT_FILE,))
        self.assertEqual(plan.files[2].action, 'create')
        self.assertEqual(snapshot(self.home), before)
        self.assertFalse(
            (self.config_dir / place_catalogue.PLACE_HISTORY_NAME).exists())

        missing = base_input()
        missing['deployment'] = {'roles': {'pm': {'places': ['absent']}}}
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            self.plan(missing)
        self.assertEqual(caught.exception.code, 'DEPLOYMENT_UNKNOWN_PLACE')
        places.unlink()
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            self.plan(document)
        self.assertEqual(caught.exception.code,
                         place_catalogue.PLACE_CATALOGUE_ABSENT)


if __name__ == '__main__':
    unittest.main()
