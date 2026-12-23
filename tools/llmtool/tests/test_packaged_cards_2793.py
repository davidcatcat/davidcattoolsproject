"""Tests for packaged role cards read through a caller-supplied reader."""

import hashlib
import unittest
from unittest.mock import patch

from llmtool import skill_manifest as skill_manifest_module
from llmtool.skill_manifest import (
    PACKAGED_CARD_ROOT,
    SKILL_MANIFEST_NOT_UTF8,
    SKILL_MANIFEST_PACKAGE_INVALID,
    SKILL_MANIFEST_PATH_MISSING,
    SKILL_MANIFEST_PREFIX_TOO_LARGE,
    SKILL_MANIFEST_ROLE_INVALID,
    SKILL_MANIFEST_ROUTE_INVALID,
    SkillManifestError,
    build_packaged_cards,
    role_card_prefix,
    role_card_routes,
)


DIGEST_A = 'a' * 64
DIGEST_B = 'b' * 64
PACKAGE = {
    'name': 'llmtool',
    'version': '1.2.3',
    'manifest_sha256': DIGEST_A,
}
PATHS = {
    'common-core': PACKAGED_CARD_ROOT + '/common-core.md',
    'developer': PACKAGED_CARD_ROOT + '/developer.md',
    'reviewer': PACKAGED_CARD_ROOT + '/reviewer.md',
    'formal-verdict': PACKAGED_CARD_ROOT + '/formal-verdict.md',
    'debug': PACKAGED_CARD_ROOT + '/debug.md',
    'debug-report': PACKAGED_CARD_ROOT + '/debug-report.md',
}
FILES = {
    PATHS['common-core']: b'common core\n',
    PATHS['developer']: b'developer\n',
    PATHS['reviewer']: b'reviewer\n',
    PATHS['formal-verdict']: b'verdict\n',
    PATHS['debug']: b'debug\n',
    PATHS['debug-report']: b'report\n',
}
EXPECTED = {
    'developer': ('common-core', 'developer'),
    'review': ('common-core', 'reviewer', 'formal-verdict'),
    'debug': ('common-core', 'debug', 'debug-report'),
}


class PackagedCardsTests(unittest.TestCase):
    def _build(self, kind='developer', route='claude-developer', package=PACKAGE,
               files=FILES):
        calls = []

        def reader(path, largest_size):
            calls.append((path, largest_size))
            return files.get(path)

        built = build_packaged_cards(kind, route, package, reader)
        return built, calls

    def _assert_code(self, code, kind='developer', route='claude-developer',
                     package=PACKAGE, files=FILES, reader=None):
        if reader is None:
            def reader(path, largest_size):
                return files.get(path)
        with self.assertRaises(SkillManifestError) as caught:
            build_packaged_cards(kind, route, package, reader)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.args, (code,))
        self.assertEqual(str(caught.exception), code)

    def test_each_kind_gives_cards_in_order_with_package_identity(self):
        for kind, keys in EXPECTED.items():
            routes = role_card_routes() if kind == 'developer' else (None,)
            for route in routes:
                with self.subTest(kind=kind, route=route):
                    built, calls = self._build(kind=kind, route=route)
                    expected_paths = [PATHS[key] for key in keys]
                    self.assertEqual(
                        [card['path'] for card in built['cards']],
                        expected_paths,
                    )
                    self.assertEqual([call[0] for call in calls], expected_paths)
                    self.assertTrue(all(
                        call[1] == skill_manifest_module.MAX_SKILL_FILE_SIZE
                        for call in calls
                    ))
                    for card, key in zip(built['cards'], keys):
                        content = FILES[PATHS[key]]
                        self.assertEqual(card['text'], content.decode('utf-8'))
                        self.assertEqual(
                            card['sha256'], hashlib.sha256(content).hexdigest())
                        self.assertEqual(card['size'], len(content))
                    self.assertEqual(built['schema_version'], 1)
                    self.assertEqual(built['package'], PACKAGE)
                    self.assertNotIn('commit', built)
                    self.assertEqual(built['role'], kind)
                    self.assertEqual(
                        built['route'], route if kind == 'developer' else kind)
                    self.assertEqual(len(built['cards_sha256']), 64)
                    self.assertEqual(
                        built['prefix_size'],
                        sum(card['size'] for card in built['cards']),
                    )
                    again, _ = self._build(kind=kind, route=route)
                    self.assertEqual(built, again)

    def test_reviewer_kind_alias_is_the_review_role(self):
        review, _ = self._build(kind='review', route=None)
        reviewer, _ = self._build(kind='reviewer', route=None)
        self.assertEqual(reviewer, review)
        self.assertEqual(reviewer['role'], 'review')
        self.assertEqual(reviewer['route'], 'review')

    def test_role_card_prefix_builds_the_prompt_text_unchanged(self):
        for kind, keys in EXPECTED.items():
            with self.subTest(kind=kind):
                built, _ = self._build(kind=kind, route=(
                    'claude-developer' if kind == 'developer' else kind))
                sections = []
                for key in keys:
                    path = PATHS[key]
                    sections.append(
                        '\nREQUIRED_SKILL_BEGIN path=' + path + '\n' +
                        FILES[path].decode('utf-8') +
                        '\nREQUIRED_SKILL_END path=' + path)
                self.assertEqual(role_card_prefix(built), ''.join(sections))

    def test_digest_changes_with_another_version_or_package_identity(self):
        base, _ = self._build()
        same_cards_new_version, _ = self._build(package={
            **PACKAGE, 'version': '1.2.4'})
        other_name, _ = self._build(package={
            **PACKAGE, 'name': 'other-package'})
        other_manifest, _ = self._build(package={
            **PACKAGE, 'manifest_sha256': DIGEST_B})
        other_route, _ = self._build(route='opencode-developer')
        for built in (same_cards_new_version, other_name, other_manifest,
                      other_route):
            self.assertNotEqual(built['cards_sha256'], base['cards_sha256'])
        self.assertEqual(other_name['cards'], base['cards'])
        self.assertEqual(other_route['cards'], base['cards'])

    def test_unknown_kind_and_route_are_refused(self):
        for kind in ('unknown', 'pm', 'Developer', '', None, 1):
            with self.subTest(kind=kind):
                self._assert_code(SKILL_MANIFEST_ROLE_INVALID, kind=kind)
        for kind, route in (
                ('developer', 'unknown'),
                ('developer', None),
                ('developer', 'claude'),
                ('review', 'opencode-developer'),
                ('review', 'debug'),
                ('debug', 'developer')):
            with self.subTest(kind=kind, route=route):
                self._assert_code(
                    SKILL_MANIFEST_ROUTE_INVALID, kind=kind, route=route)

    def test_missing_empty_refused_or_unreadable_texts_are_refused(self):
        for label, files in (
                ('missing', {}),
                ('empty', {**FILES, PATHS['developer']: b''}),
                ('not bytes', {**FILES, PATHS['developer']: 'developer\n'})):
            with self.subTest(case=label):
                self._assert_code(
                    SKILL_MANIFEST_PATH_MISSING, files=files)
        for error in (RuntimeError('MACHINE_PATH_SHOULD_NOT_LEAK'),
                      OSError('MACHINE_PATH_SHOULD_NOT_LEAK'), None):
            with self.subTest(error=type(error).__name__):
                def refusing(path, largest_size, error=error):
                    if path == PATHS['developer']:
                        if error is None:
                            return None
                        raise error
                    return FILES.get(path)
                self._assert_code(
                    SKILL_MANIFEST_PATH_MISSING, reader=refusing)
        self._assert_code(SKILL_MANIFEST_PATH_MISSING, reader='not callable')

    def test_non_utf8_text_is_refused(self):
        for kind, path in (
                ('developer', PATHS['developer']),
                ('review', PATHS['reviewer']),
                ('debug', PATHS['debug-report'])):
            with self.subTest(kind=kind):
                files = {**FILES, path: b'\xff'}
                self._assert_code(
                    SKILL_MANIFEST_NOT_UTF8, kind=kind,
                    route='claude-developer' if kind == 'developer' else kind,
                    files=files)

    def test_texts_over_each_kind_limit_are_refused(self):
        limits = {
            'developer': 14 * 1024,
            'review': 24 * 1024,
            'debug': 14 * 1024,
        }
        for kind, limit in limits.items():
            route = 'claude-developer' if kind == 'developer' else kind
            keys = EXPECTED[kind]
            rest = sum(len(FILES[PATHS[key]]) for key in keys[1:])
            with self.subTest(kind=kind, boundary='at limit'):
                files = {**FILES,
                         PATHS['common-core']: b'x' * (limit - rest)}
                built, _ = self._build(kind=kind, route=route, files=files)
                self.assertEqual(built['prefix_size'], limit)
            with self.subTest(kind=kind, boundary='over limit'):
                files = {**FILES,
                         PATHS['common-core']: b'x' * (limit - rest + 1)}
                self._assert_code(
                    SKILL_MANIFEST_PREFIX_TOO_LARGE, kind=kind,
                    route=route, files=files)

    def test_invalid_package_identity_is_refused_with_one_fixed_code(self):
        self.assertNotEqual(
            SKILL_MANIFEST_PACKAGE_INVALID, SKILL_MANIFEST_ROLE_INVALID)
        bad_packages = (
            None,
            [],
            'llmtool',
            {},
            {'name': 'llmtool', 'version': '1.2.3'},
            {**PACKAGE, 'extra': 'value'},
            {**PACKAGE, 'name': ''},
            {**PACKAGE, 'version': ''},
            {**PACKAGE, 'name': 1},
            {**PACKAGE, 'version': None},
            {**PACKAGE, 'manifest_sha256': ''},
            {**PACKAGE, 'manifest_sha256': DIGEST_A.upper()},
            {**PACKAGE, 'manifest_sha256': 'a' * 63},
            {**PACKAGE, 'manifest_sha256': 'g' * 64},
            {**PACKAGE, 'manifest_sha256': 'a' * 64 + '\n'},
            {**PACKAGE, 'manifest_sha256': None},
        )
        for package in bad_packages:
            with self.subTest(package=package):
                self._assert_code(
                    SKILL_MANIFEST_PACKAGE_INVALID, package=package)

    def test_builder_uses_no_git_and_opens_no_file(self):
        def reader(path, largest_size):
            return FILES.get(path)

        with patch.object(
                skill_manifest_module.subprocess, 'run',
                side_effect=AssertionError('git started')), \
                patch.object(
                    skill_manifest_module.subprocess, 'Popen',
                    side_effect=AssertionError('program started')), \
                patch('builtins.open',
                      side_effect=AssertionError('file opened')), \
                patch.object(
                    skill_manifest_module.os, 'open',
                    side_effect=AssertionError('file opened')):
            for kind in EXPECTED:
                route = 'claude-developer' if kind == 'developer' else kind
                built = build_packaged_cards(
                    kind, route, PACKAGE, reader)
                self.assertTrue(role_card_prefix(built))


if __name__ == '__main__':
    unittest.main()
