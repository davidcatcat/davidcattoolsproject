"""Reconfiguring an already set-up user through the user-config plan and apply.

Every test uses a temporary HOME with synthetic inputs: the repository slug,
model names, hosts and references are invented, and no credential-shaped
value appears.  No test asserts timing, starts a process or uses the network.
The behaviour under test is ``user_config_plan.build_user_config_plan`` (with
the extra files of ``user_config_places_plan.plan_extra_files``) and
``user_config_apply.apply_user_config_plan``.
"""

import copy
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest

from llmtool import policy_template, user_config_apply as uca
from llmtool import user_config_plan as ucp

REPOSITORY = {'slug': 'example/synthetic', 'dispatch_issue': 7,
              'dispatch_evidence_pr': 8}
EVIDENCE = 'https://github.com/example/synthetic/issues/7'
DECIDED_AT = '2026-01-01'
AGY_MODEL = 'gemini-synthetic-model'
AGY_MODEL_NEW = 'gemini-synthetic-newer'
SETTING_KEY = 'single_ai_mode'
EXPECTED_FILES = (ucp.POLICY_FILE, ucp.ROUTES_FILE, ucp.SINGLE_AI_MODE_FILE,
                  ucp.PLACES_FILE, ucp.DEPLOYMENT_FILE)


def ssh_place(place_id, host, signin):
    return {
        'id': place_id,
        'kind': 'ssh',
        'host': host,
        'user': 'runner',
        'repo_path': '/srv/repo',
        'python': '/usr/bin/python3',
        'capacity': 2,
        'routes': {'claude': {
            'executable': '/usr/local/bin/claude',
            'signin': signin,
            'confinement': 'place',
        }},
    }


def places_document():
    return {'places': [
        ssh_place('run-1', 'build.example', '/srv/claude/acct-alpha'),
        ssh_place('run-2', 'build2.example', '/srv/claude/acct-beta'),
    ]}


def deployment_document():
    return {
        'roles': {'claude-developer': {
            'places': ['run-1'], 'commands': {'run-1': 'on'}}},
        'tests': {'in_run': ['run-1']},
    }


def base_input():
    return {
        'schema_version': 1,
        'repository': dict(REPOSITORY),
        'policy': {'evidence_ref': EVIDENCE, 'decided_at': DECIDED_AT},
        'developer_routes': {
            'agy': {'default_model': AGY_MODEL, 'default_effort': 'low'},
        },
        SETTING_KEY: True,
        'places': places_document(),
        'deployment': deployment_document(),
    }


def encode(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


def snapshot(root):
    """Map each entry under ``root`` to its kind, mode and bytes or target."""
    found = {}
    root = Path(root)
    for path in sorted(root.rglob('*')):
        info = path.lstat()
        relative = str(path.relative_to(root))
        if stat.S_ISLNK(info.st_mode):
            found[relative] = ('link', os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            found[relative] = ('dir', stat.S_IMODE(info.st_mode))
        elif stat.S_ISREG(info.st_mode):
            found[relative] = ('file', stat.S_IMODE(info.st_mode),
                               info.st_mtime_ns, info.st_ctime_ns,
                               path.read_bytes())
        else:
            found[relative] = ('other', info.st_mode)
    return found


class ReconfigureTest(unittest.TestCase):
    def new_user(self):
        temp = tempfile.mkdtemp(prefix='llmtool-setup-reconfigure-')
        self.addCleanup(shutil.rmtree, temp, True)
        home = Path(temp).resolve()
        (home / '.config').mkdir()
        (home / '.config').chmod(0o755)
        config_dir = home / '.config' / 'llmtool'
        config_dir.mkdir(mode=0o700)
        config_dir.chmod(0o700)

        # Files setup does not own, including one in a subdirectory.
        notes = config_dir / 'user-notes.txt'
        notes.write_bytes(b'synthetic notes kept byte for byte\n')
        notes.chmod(0o644)
        extras = config_dir / 'extras'
        extras.mkdir()
        extras.chmod(0o755)
        kept = extras / 'keep.json'
        kept.write_bytes(b'{"synthetic": "unowned"}')
        kept.chmod(0o644)

        # An existing dispatch policy with non-planner formatting and an
        # allowed worker entry: setup must keep these exact bytes.
        policy = policy_template.build_all_paused_policy(
            dict(REPOSITORY), EVIDENCE, DECIDED_AT)
        policy['workers']['codex-developer']['dispatch'] = 'ALLOWED'
        policy_bytes = json.dumps(policy, indent=4).encode('ascii')
        policy_path = config_dir / ucp.POLICY_FILE
        policy_path.write_bytes(policy_bytes)
        policy_path.chmod(0o600)
        return home, config_dir, policy_bytes

    def build(self, home, document):
        return ucp.build_user_config_plan(
            encode(document), env={}, home=str(home))

    def apply(self, home, document, digest):
        return uca.apply_user_config_plan(
            encode(document), digest, env={}, home=str(home))

    def set_up_user(self):
        home, config_dir, policy_bytes = self.new_user()
        unowned_before = snapshot(home)
        plan = self.build(home, base_input())
        actions = {item.name: item.action for item in plan.files}
        self.assertEqual(actions, {
            ucp.POLICY_FILE: 'keep',
            ucp.ROUTES_FILE: 'create',
            ucp.SINGLE_AI_MODE_FILE: 'create',
            ucp.PLACES_FILE: 'create',
            ucp.DEPLOYMENT_FILE: 'create',
        })
        result = self.apply(home, base_input(), plan.plan_digest)
        self.assertEqual(
            [item.action for item in result.files],
            ['kept', 'created', 'created', 'created', 'created'])
        after = snapshot(home)
        for relative in ('.config/llmtool/user-notes.txt',
                         '.config/llmtool/extras',
                         '.config/llmtool/extras/keep.json',
                         '.config/llmtool/' + ucp.POLICY_FILE):
            self.assertEqual(after[relative], unowned_before[relative],
                             relative)
        self.assertEqual(
            (config_dir / ucp.POLICY_FILE).read_bytes(), policy_bytes)
        return home, config_dir, policy_bytes

    def changed_inputs(self):
        route = base_input()
        route['developer_routes']['agy']['default_model'] = AGY_MODEL_NEW
        single = base_input()
        single[SETTING_KEY] = False
        place = base_input()
        place['places']['places'].append({
            'id': 'local-2', 'kind': 'local', 'capacity': 1,
            'routes': {'codex': {
                'executable': '/usr/local/bin/codex',
                'signin': '/srv/codex', 'confinement': 'route'}}})
        deployment = base_input()
        role = deployment['deployment']['roles']['claude-developer']
        role['places'].append('run-2')
        role['commands']['run-2'] = 'on'
        deployment['deployment']['tests']['in_run'].append('run-2')
        return (
            ('route', route, ucp.ROUTES_FILE),
            ('single-ai-mode', single, ucp.SINGLE_AI_MODE_FILE),
            ('place', place, ucp.PLACES_FILE),
            ('deployment', deployment, ucp.DEPLOYMENT_FILE),
        )

    def test_same_input_keeps_every_file_and_apply_changes_nothing(self):
        home, config_dir, policy_bytes = self.set_up_user()
        before = snapshot(home)

        again = self.build(home, base_input())

        self.assertEqual(tuple(item.name for item in again.files),
                         EXPECTED_FILES)
        self.assertEqual([item.action for item in again.files],
                         ['keep'] * len(EXPECTED_FILES))
        result = self.apply(home, base_input(), again.plan_digest)
        self.assertEqual([item.action for item in result.files],
                         ['kept'] * len(EXPECTED_FILES))
        self.assertEqual(snapshot(home), before)
        self.assertEqual(
            (config_dir / ucp.POLICY_FILE).read_bytes(), policy_bytes)
        self.assertNotIn('progress.json',
                         {path.name for path in config_dir.iterdir()})

    def test_changed_input_updates_only_the_file_it_touches(self):
        for label, document, target_name in self.changed_inputs():
            with self.subTest(label=label):
                home, config_dir, policy_bytes = self.set_up_user()
                before = snapshot(home)

                plan = self.build(home, document)

                actions = {item.name: item.action for item in plan.files}
                self.assertEqual(
                    tuple(item.name for item in plan.files), EXPECTED_FILES)
                for name in EXPECTED_FILES:
                    expected = 'update' if name == target_name else 'keep'
                    self.assertEqual(actions[name], expected, name)
                result = self.apply(home, document, plan.plan_digest)
                outcomes = {item.name: item.action for item in result.files}
                for name in EXPECTED_FILES:
                    expected = 'updated' if name == target_name else 'kept'
                    self.assertEqual(outcomes[name], expected, name)

                after = snapshot(home)
                target_key = '.config/llmtool/' + target_name
                self.assertEqual(set(after), set(before))
                for relative, entry in before.items():
                    if relative != target_key:
                        self.assertEqual(after[relative], entry, relative)
                planned = {item.name: item.planned_bytes
                           for item in plan.files}[target_name]
                self.assertEqual(
                    (config_dir / target_name).read_bytes(), planned)
                self.assertNotEqual(
                    (config_dir / target_name).read_bytes(),
                    before[target_key][-1])
                self.assertEqual(
                    (config_dir / ucp.POLICY_FILE).read_bytes(),
                    policy_bytes)

    def test_stale_plan_is_refused_at_apply_by_its_digest(self):
        cases = (
            ('route', ucp.ROUTES_FILE),
            ('place', ucp.PLACES_FILE),
        )
        changed = {label: document
                   for label, document, _name in self.changed_inputs()}
        for label, filename in cases:
            with self.subTest(label=label):
                home, config_dir, policy_bytes = self.set_up_user()
                document = changed[label]
                plan = self.build(home, document)
                path = config_dir / filename
                path.write_bytes(path.read_bytes() + b'\n')
                path.chmod(0o600)
                after_change = snapshot(home)

                with self.assertRaises(uca.UserConfigApplyError) as caught:
                    self.apply(home, document, plan.plan_digest)

                self.assertEqual(caught.exception.code,
                                 uca.USER_CONFIG_APPLY_DIGEST_MISMATCH)
                self.assertEqual(snapshot(home), after_change)
                self.assertEqual(
                    (config_dir / ucp.POLICY_FILE).read_bytes(), policy_bytes)


if __name__ == '__main__':
    unittest.main()
