"""Tests for llmtool.lifecycle_inventory (Issue #2793)."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from llmtool import (
    formal_review_setting,
    gateway_profiles,
    lifecycle_inventory as li,
    remote_check_setting,
    reviewer_setting,
    uninstall_report,
    user_config_places_plan,
    user_config_plan,
    validated_read_cache,
)
from llmtool.user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
    UserConfigDirError,
)


class LifecycleInventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='llmtool-lcinv-test-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home = self.tmp / 'home'
        self.home.mkdir()
        self.cfg_dir = self.home / '.config' / 'llmtool'

    def _write_cfg_file(self, name: str, data: bytes | str) -> Path:
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        target = self.cfg_dir / name
        if isinstance(data, bytes):
            target.write_bytes(data)
        else:
            target.write_text(data, encoding='utf-8')
        return target

    def test_listed_files_match_owning_module_constants(self):
        self.assertEqual(
            li.PER_USER_FILES,
            (
                'config.yaml',
                user_config_plan.POLICY_FILE,
                user_config_plan.ROUTES_FILE,
                user_config_plan.SINGLE_AI_MODE_FILE,
                user_config_places_plan.PLACES_FILE,
                user_config_places_plan.DEPLOYMENT_FILE,
                'registry.json',
                'owner-anchors.json',
                reviewer_setting.setting_path().name,
                Path(formal_review_setting.SETTING_RELATIVE).name,
                Path(validated_read_cache.SETTING_RELATIVE).name,
                gateway_profiles.default_path().name,
                remote_check_setting.SETTING_NAME,
            ),
        )

    def test_absent_directory_reports_all_absent_and_writes_nothing(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            entries = li.inventory_per_user_files({}, str(self.home))

        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(stderr.getvalue(), '')
        self.assertFalse(self.cfg_dir.exists())
        self.assertEqual(len(entries), len(li.PER_USER_FILES))
        for name, entry in zip(li.PER_USER_FILES, entries):
            self.assertEqual(entry.name, name)
            self.assertEqual(entry.path, str(self.cfg_dir / name))
            self.assertEqual(entry.state, li.STATE_ABSENT)
            self.assertIsNone(entry.schema_version)

    def test_xdg_config_home_override_is_used_and_relative_is_refused(self):
        xdg_dir = self.tmp / 'custom-xdg'
        config_dir = xdg_dir / 'llmtool'
        config_dir.mkdir(parents=True)
        (config_dir / li.POLICY_FILE).write_text(
            json.dumps({'schema_version': 2, 'note': 'synthetic'}),
            encoding='utf-8',
        )
        entries = li.inventory_per_user_files(
            {XDG_CONFIG_HOME_ENV: str(xdg_dir)},
            str(self.home),
        )
        by_name = {entry.name: entry for entry in entries}
        self.assertEqual(by_name[li.POLICY_FILE].path, str(config_dir / li.POLICY_FILE))
        self.assertEqual(by_name[li.POLICY_FILE].state, li.STATE_VERSIONED)
        self.assertEqual(by_name[li.POLICY_FILE].schema_version, 2)
        self.assertEqual(by_name[li.CONFIG_FILE].state, li.STATE_ABSENT)

        with self.assertRaises(UserConfigDirError) as caught:
            li.inventory_per_user_files({XDG_CONFIG_HOME_ENV: 'relative/cfg'}, str(self.home))
        self.assertEqual(caught.exception.code, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)

    def test_process_environment_is_not_consulted(self):
        xdg_dir = self.tmp / 'unused-xdg'
        xdg_dir.mkdir()
        (xdg_dir / li.POLICY_FILE).write_text(
            json.dumps({'schema_version': 9}),
            encoding='utf-8',
        )
        with mock.patch.dict(os.environ, {XDG_CONFIG_HOME_ENV: str(xdg_dir)}):
            entries = li.inventory_per_user_files({}, str(self.home))
        self.assertTrue(all(entry.state == li.STATE_ABSENT for entry in entries))

    def test_every_state_across_synthetic_files(self):
        self._write_cfg_file(li.CONFIG_FILE, 'active_provider: default\n')
        self._write_cfg_file(
            li.POLICY_FILE,
            json.dumps({'schema_version': 1, 'label': 'synthetic-policy-value'}),
        )
        self._write_cfg_file(
            li.ROUTES_FILE,
            json.dumps({'schema_version': 3, 'label': 'synthetic-routes-value'}),
        )
        self._write_cfg_file(
            li.SINGLE_AI_MODE_FILE,
            json.dumps({'single_ai_mode': False}),
        )
        self._write_cfg_file(li.PLACES_FILE, '{not valid json')
        self._write_cfg_file(li.DEPLOYMENT_FILE, b'x' * (li.MAX_FILE_BYTES + 1))

        # Symlink (refused) for registry.json
        target = self.tmp / 'outside.json'
        target.write_text(json.dumps({'schema_version': 1}), encoding='utf-8')
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        (self.cfg_dir / li.REGISTRY_FILE).symlink_to(target)

        # owner-anchors.json left absent
        before_names = sorted(p.name for p in self.cfg_dir.iterdir())
        entries = li.inventory_per_user_files({}, str(self.home))
        after_names = sorted(p.name for p in self.cfg_dir.iterdir())
        self.assertEqual(before_names, after_names)

        by_name = {entry.name: entry for entry in entries}
        self.assertEqual(by_name[li.CONFIG_FILE].state, li.STATE_UNVERSIONED)
        self.assertIsNone(by_name[li.CONFIG_FILE].schema_version)

        self.assertEqual(by_name[li.POLICY_FILE].state, li.STATE_VERSIONED)
        self.assertEqual(by_name[li.POLICY_FILE].schema_version, 1)

        self.assertEqual(by_name[li.ROUTES_FILE].state, li.STATE_VERSIONED)
        self.assertEqual(by_name[li.ROUTES_FILE].schema_version, 3)

        self.assertEqual(by_name[li.SINGLE_AI_MODE_FILE].state, li.STATE_UNVERSIONED)
        self.assertIsNone(by_name[li.SINGLE_AI_MODE_FILE].schema_version)

        self.assertEqual(by_name[li.PLACES_FILE].state, li.STATE_UNREADABLE)
        self.assertIsNone(by_name[li.PLACES_FILE].schema_version)

        self.assertEqual(by_name[li.DEPLOYMENT_FILE].state, li.STATE_UNREADABLE)
        self.assertIsNone(by_name[li.DEPLOYMENT_FILE].schema_version)

        self.assertEqual(by_name[li.REGISTRY_FILE].state, li.STATE_REFUSED)
        self.assertIsNone(by_name[li.REGISTRY_FILE].schema_version)

        self.assertEqual(by_name[li.OWNER_ANCHORS_FILE].state, li.STATE_ABSENT)
        self.assertIsNone(by_name[li.OWNER_ANCHORS_FILE].schema_version)

        # No file content or non-version value is returned anywhere in entries.
        serialized = repr(entries)
        self.assertNotIn('synthetic-policy-value', serialized)
        self.assertNotIn('synthetic-routes-value', serialized)
        self.assertNotIn('active_provider', serialized)
        self.assertNotIn('single_ai_mode', serialized)

    def test_unreadable_edge_cases_for_json_and_yaml(self):
        # Empty YAML is valid and unversioned.
        self._write_cfg_file(li.CONFIG_FILE, '')
        # Non-integer schema_version (bool, str, float) is unreadable.
        self._write_cfg_file(li.POLICY_FILE, json.dumps({'schema_version': True}))
        self._write_cfg_file(li.ROUTES_FILE, json.dumps({'schema_version': '1'}))
        self._write_cfg_file(li.SINGLE_AI_MODE_FILE, json.dumps({'schema_version': 1.5}))
        # Non-object JSON is unreadable.
        self._write_cfg_file(li.PLACES_FILE, '[1, 2, 3]')
        # Duplicate JSON keys are unreadable.
        self._write_cfg_file(li.DEPLOYMENT_FILE, '{"a": 1, "a": 2}')
        # UTF-8 BOM is unreadable.
        self._write_cfg_file(li.REGISTRY_FILE, b'\xef\xbb\xbf{"schema_version": 1}')
        # Invalid UTF-8 is unreadable.
        self._write_cfg_file(li.OWNER_ANCHORS_FILE, b'\xff\xfe')
        for name in (
            li.REVIEWERS_FILE,
            li.FORMAL_REVIEW_FILE,
            li.VALIDATED_READ_CACHE_FILE,
            li.GATEWAY_PROFILES_FILE,
            li.REMOTE_CHECK_SETTING_FILE,
        ):
            self._write_cfg_file(name, b'\xff\xfe')

        entries = li.inventory_per_user_files({}, str(self.home))
        by_name = {entry.name: entry for entry in entries}
        self.assertEqual(by_name[li.CONFIG_FILE].state, li.STATE_UNVERSIONED)
        for name in li.PER_USER_FILES[1:]:
            self.assertEqual(by_name[name].state, li.STATE_UNREADABLE, name)
            self.assertIsNone(by_name[name].schema_version, name)

    def test_yaml_unreadable_cases(self):
        for payload in (
            'a: [unclosed\n',
            '- item1\n- item2\n',
            'a: &ref\n  k: 1\nb: *ref\n',
            'a: 1\na: 2\n',
            b'x' * (li.MAX_FILE_BYTES + 1),
        ):
            self._write_cfg_file(li.CONFIG_FILE, payload)
            entries = li.inventory_per_user_files({}, str(self.home))
            self.assertEqual(entries[0].state, li.STATE_UNREADABLE)
            self.assertIsNone(entries[0].schema_version)

    def test_refused_non_regular_file_broken_symlink_and_unowned_file(self):
        # Directory in place of a file -> refused.
        (self.cfg_dir / li.CONFIG_FILE).mkdir(parents=True)
        # Broken symlink -> refused.
        (self.cfg_dir / li.POLICY_FILE).symlink_to(self.tmp / 'does-not-exist')
        # Regular file owned by another uid -> refused.
        self._write_cfg_file(li.ROUTES_FILE, json.dumps({'schema_version': 1}))

        real_lstat = os.lstat

        def fake_lstat(path, *args, **kwargs):
            res = real_lstat(path, *args, **kwargs)
            if str(path).endswith(li.ROUTES_FILE):
                values = list(res)
                values[4] = res.st_uid + 1  # st_uid
                return os.stat_result(values)
            return res

        with mock.patch.object(os, 'lstat', side_effect=fake_lstat):
            entries = li.inventory_per_user_files({}, str(self.home))

        by_name = {entry.name: entry for entry in entries}
        self.assertEqual(by_name[li.CONFIG_FILE].state, li.STATE_REFUSED)
        self.assertEqual(by_name[li.POLICY_FILE].state, li.STATE_REFUSED)
        self.assertEqual(by_name[li.ROUTES_FILE].state, li.STATE_REFUSED)

    def test_refused_when_config_dir_is_symlink_or_not_directory(self):
        real_dir = self.tmp / 'real-dir'
        real_dir.mkdir()
        (real_dir / li.POLICY_FILE).write_text(
            json.dumps({'schema_version': 1}),
            encoding='utf-8',
        )
        self.cfg_dir.parent.mkdir(parents=True, exist_ok=True)
        self.cfg_dir.symlink_to(real_dir)

        entries = li.inventory_per_user_files({}, str(self.home))
        self.assertTrue(all(entry.state == li.STATE_REFUSED for entry in entries))

        self.cfg_dir.unlink()
        self.cfg_dir.write_text('not a directory', encoding='utf-8')
        entries = li.inventory_per_user_files({}, str(self.home))
        self.assertTrue(all(entry.state == li.STATE_REFUSED for entry in entries))

    def test_added_settings_files_follow_existing_rules_without_content(self):
        marker = 'synthetic-added-settings-marker'
        expected = (
            (li.REVIEWERS_FILE, {'schema_version': 1, 'label': marker},
             li.STATE_VERSIONED, 1),
            (li.FORMAL_REVIEW_FILE,
             {'formal_review': 'not_required', 'label': marker},
             li.STATE_UNVERSIONED, None),
            (li.VALIDATED_READ_CACHE_FILE,
             {'validated_read_cache': 'on', 'label': marker},
             li.STATE_UNVERSIONED, None),
            (li.GATEWAY_PROFILES_FILE, {'schema_version': 1, 'label': marker},
             li.STATE_VERSIONED, 1),
            (li.REMOTE_CHECK_SETTING_FILE,
             {'example-project': {'place_id': 'build-one',
                                  'repo_path': '/srv/example-project'}},
             li.STATE_UNVERSIONED, None),
        )
        for name, payload, _state, _version in expected:
            self._write_cfg_file(name, json.dumps(payload))

        entries = li.inventory_per_user_files({}, str(self.home))
        self.assertEqual(tuple(entry.name for entry in entries), li.PER_USER_FILES)
        by_name = {entry.name: entry for entry in entries}
        for name, _payload, state, version in expected:
            self.assertEqual(by_name[name].state, state, name)
            self.assertEqual(by_name[name].schema_version, version, name)
            self.assertEqual(by_name[name].path, str(self.cfg_dir / name), name)

        serialized = repr(entries)
        self.assertNotIn(marker, serialized)
        self.assertNotIn('not_required', serialized)
        self.assertNotIn('validated_read_cache', serialized)
        self.assertNotIn('example-project', serialized)
        self.assertNotIn('build-one', serialized)
        self.assertNotIn('/srv/example-project', serialized)

    def test_added_file_at_own_reader_size_limit_is_not_refused_for_size(self):
        limits = (
            (li.REVIEWERS_FILE, reviewer_setting.MAX_BYTES,
             {'schema_version': 1}, li.STATE_VERSIONED, 1),
            (li.FORMAL_REVIEW_FILE, formal_review_setting.MAX_SETTING_BYTES,
             {'formal_review': 'not_required'}, li.STATE_UNVERSIONED, None),
            (li.VALIDATED_READ_CACHE_FILE,
             validated_read_cache.MAX_SETTING_BYTES,
             {'validated_read_cache': 'on'}, li.STATE_UNVERSIONED, None),
            (li.GATEWAY_PROFILES_FILE, gateway_profiles.FILE_LIMIT,
             {'schema_version': 1}, li.STATE_VERSIONED, 1),
            (li.REMOTE_CHECK_SETTING_FILE, remote_check_setting.MAX_SETTING_BYTES,
             {'example-project': {'place_id': 'build-one',
                                  'repo_path': '/srv/example-project'}},
             li.STATE_UNVERSIONED, None),
        )
        for name, size, payload, state, version in limits:
            with self.subTest(name=name):
                raw = json.dumps(payload).encode('ascii')
                self.assertLessEqual(len(raw), size)
                target = self._write_cfg_file(name, raw + b' ' * (size - len(raw)))
                self.assertEqual(target.stat().st_size, size)

                entries = li.inventory_per_user_files({}, str(self.home))
                entry = {item.name: item for item in entries}[name]
                self.assertEqual(entry.state, state)
                self.assertEqual(entry.schema_version, version)

    def test_uninstall_report_names_added_settings_files_without_content(self):
        marker = 'synthetic-uninstall-report-marker'
        payloads = (
            (li.REVIEWERS_FILE, {'schema_version': 1, 'label': marker},
             'versioned, schema version 1'),
            (li.FORMAL_REVIEW_FILE,
             {'formal_review': 'not_required', 'label': marker}, 'unversioned'),
            (li.VALIDATED_READ_CACHE_FILE,
             {'validated_read_cache': 'on', 'label': marker}, 'unversioned'),
            (li.GATEWAY_PROFILES_FILE, {'schema_version': 1, 'label': marker},
             'versioned, schema version 1'),
            (li.REMOTE_CHECK_SETTING_FILE,
             {'example-project': {'place_id': 'build-one',
                                  'repo_path': '/srv/example-project'}},
             'unversioned'),
        )
        for name, payload, _state in payloads:
            self._write_cfg_file(name, json.dumps(payload))

        lines = uninstall_report.build_report(
            home=str(self.home), environ={'HOME': str(self.home)})
        reported_names = [
            line[5:].split(':', 1)[0]
            for line in lines
            if line.startswith('file ')
        ]
        self.assertEqual(reported_names, [*li.PER_USER_FILES, li.TRUST_FILE])
        for name, _payload, state in payloads:
            expected = 'file %s: %s (%s)' % (
                name, self.cfg_dir / name, state)
            self.assertIn(expected, lines)

        text = '\n'.join(lines)
        self.assertNotIn(marker, text)
        self.assertNotIn('not_required', text)


if __name__ == '__main__':
    unittest.main()
