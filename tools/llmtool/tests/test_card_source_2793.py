"""#2793: card_source names the copy that runs and builds a package's cards.

Every test builds a small packed tree in a temporary folder with the real
manifest step and points llmtool.__file__ at it. Test data rule (Owner #763 A):
card texts and versions are made-up, non-secret labels.
"""

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import llmtool
from llmtool import card_source, installed_package, skill_manifest, source_freshness
from llmtool.errors import LLMToolError

_NPM = str(Path(__file__).resolve().parents[1] / 'npm')
if _NPM not in sys.path:
    sys.path.insert(0, _NPM)
import pack_manifest  # noqa: E402

ROUTE = 'claude-developer'
CARDS = {
    'python/llmtool/project_cards/common-core.md': b'made-up common core card\n',
    'python/llmtool/project_cards/developer.md': b'made-up developer card\n',
}


class PackedTreeCase(unittest.TestCase):
    """Run llmtool's package checks against a packed tree of the test's own."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def pack(self, label, version='1.2.3', cards=CARDS):
        """Build one packed tree and return (tree, digest)."""
        tree = self.base / label
        files = {'python/llmtool/__init__.py': label.encode('utf-8'),
                 'package.json': json.dumps(
                     {'name': 'card-source-fixture', 'version': version}).encode('utf-8'),
                 **cards}
        for name, content in files.items():
            path = tree / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        digest = pack_manifest.write_manifest(str(tree))
        self.assertEqual(digest, hashlib.sha256(
            (tree / 'artifact-manifest.json').read_bytes()).hexdigest())
        return tree, digest

    def run_from(self, tree):
        self.patch(llmtool, '__file__', str(tree / 'python' / 'llmtool' / '__init__.py'))

    def run_from_checkout(self):
        package = self.base / 'repo' / 'tools' / 'llmtool' / 'llmtool'
        package.mkdir(parents=True, exist_ok=True)
        self.patch(llmtool, '__file__', str(package / '__init__.py'))

    @staticmethod
    def damage(tree):
        (tree / 'python/llmtool/project_cards/developer.md').write_bytes(b'changed\n')


class CardSourceTests(PackedTreeCase):

    def refused(self, code, call):
        with self.assertRaises(LLMToolError) as caught:
            call()
        self.assertEqual(caught.exception.completion_code, code)
        self.assertEqual(str(caught.exception), code)

    def test_source_checkout_is_none(self):
        self.run_from_checkout()
        self.assertIsNone(card_source.running_source())

    def test_verified_package_gives_version_and_digest_of_the_disk_now(self):
        first, first_digest = self.pack('first')
        second, second_digest = self.pack('second')
        self.assertNotEqual(first_digest, second_digest)
        for tree, digest in ((first, first_digest), (second, second_digest)):
            self.run_from(tree)
            self.assertEqual(card_source.running_source(),
                             card_source.CardPackage('1.2.3', digest))

    def test_each_doubtful_install_state_refuses_with_its_code(self):
        for state, code in (
                ('LLMTOOL_ARTIFACT_METADATA_INVALID', 'LLMTOOL_ARTIFACT_METADATA_INVALID'),
                ('LLMTOOL_ARTIFACT_IDENTITY_MISMATCH', 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'),
                ('OTHER', 'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN')):
            with self.subTest(state=state), mock.patch.object(
                    source_freshness, 'install_state', return_value=state):
                self.refused(code, card_source.running_source)

    def test_stale_source_override_does_not_let_a_doubtful_package_through(self):
        tree, _digest = self.pack('tree')
        self.damage(tree)
        self.run_from(tree)
        state = source_freshness.install_state()
        self.assertTrue(state.startswith('LLMTOOL_ARTIFACT_'))
        with mock.patch.dict(os.environ, {'LLMTOOL_ALLOW_STALE_SOURCE': '1'}):
            self.refused(state, card_source.running_source)

    def test_missing_or_badly_formed_identity_is_unverified(self):
        def identity(version='1.2.3', digest='d' * 64):
            return installed_package.InstalledPackage(self.base, 'x', version, digest)
        for answer in (object(), identity(version='1_0'), identity(version=None),
                       identity(version='1' * 129), identity(digest='D' * 64),
                       identity(digest='d' * 63), identity(digest=None)):
            with self.subTest(answer=answer), mock.patch.object(
                    installed_package, 'installed_package', return_value=answer):
                self.refused('CARD_PACKAGE_UNVERIFIED', card_source.running_source)
        with mock.patch.object(installed_package, 'installed_package',
                               side_effect=OSError('machine path')):
            self.refused('CARD_PACKAGE_UNVERIFIED', card_source.running_source)

    def test_cards_name_the_package_and_keep_the_builder_paths_and_digest(self):
        tree, digest = self.pack('tree')
        self.run_from(tree)
        built = card_source.build_package_cards(card_source.running_source(), ROUTE)
        expected = skill_manifest.build_packaged_cards(
            'developer', ROUTE,
            {'name': 'card-source-fixture', 'version': '1.2.3', 'manifest_sha256': digest},
            lambda path, _limit: CARDS[path])
        del expected['package']
        self.assertEqual(built, {
            **expected, 'package_version': '1.2.3', 'package_digest': digest})
        self.assertEqual([card['path'] for card in built['cards']], list(CARDS))

    def test_cards_are_refused_when_the_copy_is_no_longer_the_given_one(self):
        tree, _digest = self.pack('tree')
        other, _other_digest = self.pack('other')
        self.run_from(tree)
        package = card_source.running_source()
        self.run_from(other)
        self.refused('CARD_PACKAGE_CHANGED',
                     lambda: card_source.build_package_cards(package, ROUTE))
        self.run_from_checkout()
        self.refused('CARD_SOURCE_CHANGED',
                     lambda: card_source.build_package_cards(package, ROUTE))

    def test_card_that_is_not_packed_is_missing(self):
        tree, _digest = self.pack('tree', cards=dict(list(CARDS.items())[:1]))
        self.run_from(tree)
        package = card_source.running_source()
        with self.assertRaises(skill_manifest.SkillManifestError) as caught:
            card_source.build_package_cards(package, ROUTE)
        self.assertEqual(caught.exception.code, 'SKILL_MANIFEST_PATH_MISSING')


if __name__ == '__main__':
    unittest.main()
