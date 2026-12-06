"""Tests for applying a confirmed per-user configuration plan (#3094 C-1b).

Every test uses a temporary HOME and a temporary outside directory.  No test
starts a process or uses the network.  All fixture values are synthetic: the
repository slug, model names, evidence reference and dates are invented, and
no credential-shaped value appears.  Failure tests inject the failure at the
write or lock boundary and still check the real behaviour.
"""

import json
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import policy_template, project_atomic_write
from llmtool import user_config_apply as uca
from llmtool import user_config_plan as ucp
from llmtool import worker_dispatch

REPOSITORY = {'slug': 'example/synthetic', 'dispatch_issue': 7,
              'dispatch_evidence_pr': 8}
EVIDENCE = 'https://github.com/example/synthetic/issues/7'
DECIDED_AT = '2026-01-01'
AGY_MODEL = 'gemini-synthetic-model'
AGY_MODEL_NEW = 'gemini-synthetic-newer'
PATTERNS = worker_dispatch._build_reference_patterns(dict(REPOSITORY))


def plan_input(agy_model=AGY_MODEL, decided_at=DECIDED_AT):
    return {
        'schema_version': 1,
        'repository': dict(REPOSITORY),
        'policy': {'evidence_ref': EVIDENCE, 'decided_at': decided_at},
        'developer_routes': {
            'agy': {'default_model': agy_model, 'default_effort': 'low'},
        },
    }


def encode(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


def routes_document(model=AGY_MODEL):
    return {
        'schema_version': 1,
        'routes': {'agy': {
            'executable': 'agy',
            'default_model': model,
            'default_effort': 'low',
            'denied_dirs': ['.gemini'],
            'state_dirs': {'policy': 'private-temp-only'},
        }},
    }


class ApplyTestBase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-apply-')
        self.addCleanup(shutil.rmtree, temp, True)
        # Resolve the macOS /var -> /private/var symlink so paths match.
        self.home = Path(temp).resolve()
        self.config_dir = self.home / '.config' / 'llmtool'
        (self.home / '.config').mkdir()
        (self.home / '.config').chmod(0o755)
        outside = tempfile.mkdtemp(prefix='llmtool-user-config-outside-')
        self.addCleanup(shutil.rmtree, outside, True)
        self.outside = Path(outside).resolve()

    def make_config_dir(self):
        self.config_dir.mkdir(mode=0o700)
        self.config_dir.chmod(0o700)

    def build(self, raw=None):
        return ucp.build_user_config_plan(
            encode(plan_input()) if raw is None else raw,
            env={}, home=str(self.home))

    def apply(self, digest, raw=None):
        return uca.apply_user_config_plan(
            encode(plan_input()) if raw is None else raw,
            digest, env={}, home=str(self.home))

    def write_routes(self, document=None):
        path = self.config_dir / ucp.ROUTES_FILE
        path.write_bytes(json.dumps(document or routes_document(), indent=4)
                         .encode('ascii'))
        path.chmod(0o600)
        return path

    def clear_targets(self):
        for name in ucp.PLANNED_FILES:
            path = self.config_dir / name
            if path.exists() or path.is_symlink():
                path.unlink()

    def entries(self):
        return {path.name for path in self.config_dir.iterdir()}

    def assertRefused(self, code, digest, raw=None,
                      error_type=uca.UserConfigApplyError):
        with self.assertRaises(error_type) as caught:
            self.apply(digest, raw)
        self.assertEqual(caught.exception.code, code, repr(caught.exception))
        return caught.exception


class CreateAndKeepTest(ApplyTestBase):
    def test_apply_creates_exactly_the_planned_files(self):
        self.make_config_dir()
        (self.config_dir / 'keep-me').write_bytes(b'untouched')
        plan = self.build()

        result = self.apply(plan.plan_digest)

        self.assertEqual(tuple(item.name for item in result.files),
                         ucp.PLANNED_FILES)
        self.assertEqual(tuple(item.action for item in result.files),
                         ('created', 'created'))
        self.assertEqual(result.plan_digest, plan.plan_digest)
        for item in plan.files:
            path = self.config_dir / item.name
            self.assertEqual(path.read_bytes(), item.planned_bytes)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual((self.config_dir / 'keep-me').read_bytes(), b'untouched')
        self.assertEqual(self.entries(), set(ucp.PLANNED_FILES) |
                         {'keep-me', 'registry.lock'})
        self.assertNotIn('progress.json', self.entries())

    def test_created_policy_is_all_paused_and_routes_keep_the_plan(self):
        self.make_config_dir()
        plan = self.build()
        self.apply(plan.plan_digest)

        policy = worker_dispatch._parse_policy(
            (self.config_dir / ucp.POLICY_FILE).read_bytes(), PATTERNS)
        self.assertEqual({entry['dispatch']
                          for entry in policy['workers'].values()}, {'PAUSED'})

    def test_absent_directory_is_created_privately(self):
        plan = self.build()
        self.assertFalse(self.config_dir.exists())

        result = self.apply(plan.plan_digest)

        self.assertEqual([item.action for item in result.files],
                         ['created', 'created'])
        self.assertTrue(self.config_dir.is_dir())
        self.assertEqual(stat.S_IMODE(self.config_dir.stat().st_mode), 0o700)

    def test_fresh_home_without_config_parent_is_created(self):
        shutil.rmtree(self.home / '.config')
        self.assertFalse((self.home / '.config').exists())
        plan = self.build()

        result = self.apply(plan.plan_digest)

        self.assertEqual([item.action for item in result.files],
                         ['created', 'created'])
        self.assertTrue(self.config_dir.is_dir())
        self.assertEqual(stat.S_IMODE(self.config_dir.stat().st_mode), 0o700)
        for item in plan.files:
            self.assertEqual((self.config_dir / item.name).read_bytes(),
                             item.planned_bytes)

    def test_second_apply_keeps_unchanged_files_untouched(self):
        self.make_config_dir()
        first = self.build()
        self.apply(first.plan_digest)
        second = self.build()
        self.assertEqual([item.action for item in second.files],
                         ['keep', 'keep'])
        before = {name: (path.stat().st_mtime_ns, path.stat().st_ctime_ns,
                         path.read_bytes())
                  for name, path in ((name, self.config_dir / name)
                                     for name in ucp.PLANNED_FILES)}

        result = self.apply(second.plan_digest)

        self.assertEqual([item.action for item in result.files],
                         ['kept', 'kept'])
        after = {name: (path.stat().st_mtime_ns, path.stat().st_ctime_ns,
                        path.read_bytes())
                 for name, path in ((name, self.config_dir / name)
                                    for name in ucp.PLANNED_FILES)}
        self.assertEqual(after, before)
        self.assertNotIn('progress.json', self.entries())


class DigestTest(ApplyTestBase):
    def test_stale_digest_refuses_and_writes_nothing(self):
        self.make_config_dir()
        plan = self.build()
        stale = '0' * 64
        self.assertNotEqual(plan.plan_digest, stale)

        self.assertRefused(uca.USER_CONFIG_APPLY_DIGEST_MISMATCH, stale)

        self.assertEqual(list(self.config_dir.iterdir()), [])

    def test_changed_state_between_confirmation_and_apply_refuses(self):
        self.make_config_dir()
        plan = self.build()
        other = policy_template.build_all_paused_policy(
            dict(REPOSITORY), EVIDENCE, '2025-06-01')
        raw = json.dumps(other).encode('ascii')
        (self.config_dir / ucp.POLICY_FILE).write_bytes(raw)

        self.assertRefused(uca.USER_CONFIG_APPLY_DIGEST_MISMATCH,
                           plan.plan_digest)

        self.assertEqual((self.config_dir / ucp.POLICY_FILE).read_bytes(), raw)
        self.assertFalse((self.config_dir / ucp.ROUTES_FILE).exists())

    def test_rebuilt_plan_under_lock_must_still_match(self):
        self.make_config_dir()
        confirmed = self.build()
        changed = self.build(raw=encode(plan_input(agy_model=AGY_MODEL_NEW)))
        self.assertNotEqual(confirmed.plan_digest, changed.plan_digest)
        calls = {'count': 0}

        def building(*args, **kwargs):
            calls['count'] += 1
            return confirmed if calls['count'] == 1 else changed

        with mock.patch.object(ucp, 'build_user_config_plan', building):
            self.assertRefused(uca.USER_CONFIG_APPLY_DIGEST_MISMATCH,
                               confirmed.plan_digest)

        self.assertEqual(calls['count'], 2)
        self.assertEqual(self.entries() - {'registry.lock'}, set())

    def test_plan_refusal_passes_through_unchanged(self):
        self.make_config_dir()
        self.assertRefused(ucp.USER_CONFIG_PLAN_INPUT_NOT_JSON, '0' * 64,
                           raw=b'not json',
                           error_type=ucp.UserConfigPlanError)
        self.assertEqual(list(self.config_dir.iterdir()), [])


class FailureTest(ApplyTestBase):
    def test_failure_at_each_file_boundary_leaves_old_or_planned_bytes(self):
        real_write = project_atomic_write.write_project_file
        for fail_at in (0, 1):
            with self.subTest(fail_at=fail_at):
                if not self.config_dir.exists():
                    self.make_config_dir()
                self.clear_targets()
                plan = self.build()
                calls = {'count': 0}

                def failing(path, raw):
                    index = calls['count']
                    calls['count'] += 1
                    if index == fail_at:
                        raise OSError('injected write failure')
                    return real_write(path, raw)

                with mock.patch.object(project_atomic_write,
                                       'write_project_file', failing):
                    self.assertRefused(uca.USER_CONFIG_APPLY_FAILED,
                                       plan.plan_digest)

                for item in plan.files:
                    path = self.config_dir / item.name
                    if path.exists():
                        self.assertEqual(path.read_bytes(), item.planned_bytes)
                self.assertEqual(self.entries() - set(ucp.PLANNED_FILES) -
                                 {'registry.lock'}, set())
                self.assertNotIn('progress.json', self.entries())

                fresh = self.build()
                result = self.apply(fresh.plan_digest)
                self.assertEqual(tuple(item.name for item in result.files),
                                 ucp.PLANNED_FILES)
                for item in fresh.files:
                    path = self.config_dir / item.name
                    self.assertEqual(path.read_bytes(), item.planned_bytes)

    def test_symlinked_target_refuses_before_any_write(self):
        self.make_config_dir()
        routes = self.write_routes(routes_document(AGY_MODEL))
        old_raw = routes.read_bytes()
        raw = encode(plan_input(agy_model=AGY_MODEL_NEW))
        plan = self.build(raw)
        self.assertEqual(plan.files[1].action, 'update')
        target = self.outside / 'routes-target.json'
        target.write_bytes(old_raw)
        real_build = ucp.build_user_config_plan
        calls = {'count': 0}

        def building(*args, **kwargs):
            result = real_build(*args, **kwargs)
            calls['count'] += 1
            if calls['count'] == 2:
                routes.unlink()
                routes.symlink_to(target)
            return result

        with mock.patch.object(ucp, 'build_user_config_plan', building):
            self.assertRefused(uca.USER_CONFIG_APPLY_FAILED,
                               plan.plan_digest, raw)

        self.assertEqual(calls['count'], 2)
        self.assertEqual(target.read_bytes(), old_raw)
        self.assertFalse((self.config_dir / ucp.POLICY_FILE).exists())

    def test_permission_failure_refuses_without_a_write(self):
        self.make_config_dir()
        plan = self.build()
        self.config_dir.chmod(0o500)
        try:
            self.assertRefused(uca.USER_CONFIG_APPLY_FAILED, plan.plan_digest)
        finally:
            self.config_dir.chmod(0o700)

        self.assertFalse((self.config_dir / ucp.POLICY_FILE).exists())
        self.assertFalse((self.config_dir / ucp.ROUTES_FILE).exists())


if __name__ == '__main__':
    unittest.main()
