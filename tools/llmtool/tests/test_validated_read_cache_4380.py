"""#4380 piece 4b part 1: setting, entry key and document of the validated-read cache.

Temporary files and injected paths only; the real user settings folder is
never read. Digests are made from plain labels at run time. No timing
assertion, no subprocess, no network.
"""

import ast
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import validated_read_cache as vrc


def digest(label):
    return hashlib.sha256(label.encode('utf-8')).hexdigest()


VALIDATOR = digest('validator one')
OTHER_VALIDATOR = digest('validator two')
RECORD = digest('record bytes')
HISTORY = digest('place history')
PATTERN = 'owner/repo#issuecomment-[0-9]+'


def keys(count, prefix='entry'):
    return [digest('%s %d' % (prefix, number)) for number in range(count)]


class SettingTests(unittest.TestCase):

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix='vrc-setting-4380-'))
        self.addCleanup(shutil.rmtree, str(self.home), True)
        self.path = vrc.setting_path(self.home)
        self.path.parent.mkdir(parents=True)
        home = mock.patch.object(Path, 'home', side_effect=AssertionError('real home read'))
        self.home_call = home.start()
        self.addCleanup(home.stop)

    def write(self, data):
        self.path.write_bytes(data if type(data) is bytes else json.dumps(data).encode('utf-8'))

    def test_path_is_beside_the_formal_review_setting(self):
        self.assertEqual(self.path, self.home / '.config' / 'llmtool' / 'validated-read-cache.json')

    def test_on_only_for_the_exact_file_and_read_fresh(self):
        self.assertFalse(vrc.enabled(self.path))
        self.write({'validated_read_cache': 'on'})
        self.assertTrue(vrc.enabled(self.path))
        self.path.unlink()
        self.assertFalse(vrc.enabled(self.path))
        self.write({'validated_read_cache': 'on'})
        self.assertTrue(vrc.enabled(self.path))
        self.home_call.assert_not_called()

    def test_other_value_is_off(self):
        for value in ('off', 'ON', 'on ', '', True, 1, None, ['on'], {'on': 'on'}):
            with self.subTest(value=value):
                self.write({'validated_read_cache': value})
                self.assertFalse(vrc.enabled(self.path))

    def test_other_shape_is_off(self):
        for data in ([{'validated_read_cache': 'on'}], 'on',
                     {'validated_read_cache': 'on', 'extra': 1},
                     {'validated-read-cache': 'on'}, {},
                     b'not json', b'\xff\xfe', b''):
            with self.subTest(data=data):
                self.write(data)
                self.assertFalse(vrc.enabled(self.path))

    def test_too_large_file_is_off(self):
        text = json.dumps({'validated_read_cache': 'on'})
        self.write((text + ' ' * vrc.MAX_SETTING_BYTES).encode('utf-8'))
        self.assertFalse(vrc.enabled(self.path))

    def test_directory_or_symlink_is_off(self):
        self.path.mkdir()
        self.assertFalse(vrc.enabled(self.path))
        self.path.rmdir()
        target = self.home / 'target.json'
        target.write_text(json.dumps({'validated_read_cache': 'on'}), encoding='utf-8')
        os.symlink(str(target), str(self.path))
        self.assertFalse(vrc.enabled(self.path))

    def test_file_of_another_user_is_off(self):
        self.write({'validated_read_cache': 'on'})
        with mock.patch.object(vrc.os, 'getuid', return_value=os.getuid() + 1):
            self.assertFalse(vrc.enabled(self.path))

    def test_unreadable_file_is_off(self):
        self.write({'validated_read_cache': 'on'})
        self.path.chmod(0)
        self.addCleanup(self.path.chmod, 0o600)
        if os.access(str(self.path), os.R_OK):
            self.skipTest('permission bits are not enforced for this user')
        self.assertFalse(vrc.enabled(self.path))

    def test_raises_nothing(self):
        self.write({'validated_read_cache': 'on'})
        with mock.patch.object(vrc.os, 'lstat', side_effect=ValueError('boom')):
            self.assertFalse(vrc.enabled(self.path))
        self.assertFalse(vrc.enabled(object()))

    def test_default_path_reads_the_injected_home(self):
        self.write({'validated_read_cache': 'on'})
        self.home_call.side_effect = None
        self.home_call.return_value = self.home
        self.assertTrue(vrc.enabled())
        self.home_call.assert_called_once_with()


class EntryKeyTests(unittest.TestCase):

    def test_equal_inputs_give_equal_fixed_length_hex(self):
        first = vrc.entry_key(RECORD, VALIDATOR, PATTERN, HISTORY)
        self.assertRegex(first, r'\A[0-9a-f]{64}\Z')
        self.assertEqual(first, vrc.entry_key(RECORD, VALIDATOR, PATTERN, HISTORY))
        self.assertRegex(vrc.entry_key(RECORD, VALIDATOR, None, None), r'\A[0-9a-f]{64}\Z')

    def test_each_changed_input_gives_a_different_key(self):
        base = vrc.entry_key(RECORD, VALIDATOR, PATTERN, HISTORY)
        variants = {
            'record digest': vrc.entry_key(digest('other bytes'), VALIDATOR, PATTERN, HISTORY),
            'validator digest': vrc.entry_key(RECORD, OTHER_VALIDATOR, PATTERN, HISTORY),
            'pattern text': vrc.entry_key(RECORD, VALIDATOR, PATTERN + 'x', HISTORY),
            'pattern none': vrc.entry_key(RECORD, VALIDATOR, None, HISTORY),
            'pattern empty': vrc.entry_key(RECORD, VALIDATOR, '', HISTORY),
            'history digest': vrc.entry_key(RECORD, VALIDATOR, PATTERN, digest('other')),
            'history none': vrc.entry_key(RECORD, VALIDATOR, PATTERN, None),
            'history empty': vrc.entry_key(RECORD, VALIDATOR, PATTERN, ''),
            'both none': vrc.entry_key(RECORD, VALIDATOR, None, None),
            'both empty': vrc.entry_key(RECORD, VALIDATOR, '', ''),
            'fields swapped': vrc.entry_key(RECORD, VALIDATOR, HISTORY, PATTERN),
            'text moved across fields': vrc.entry_key(RECORD, VALIDATOR, PATTERN + HISTORY, ''),
        }
        for label, value in variants.items():
            with self.subTest(label):
                self.assertRegex(value, r'\A[0-9a-f]{64}\Z')
                self.assertNotEqual(value, base)
        self.assertEqual(len(set(variants.values())), len(variants))

    def test_refused_inputs_give_no_key(self):
        for args in ((RECORD, None, PATTERN, HISTORY),
                     (RECORD, 'not a digest', PATTERN, HISTORY),
                     (RECORD, VALIDATOR.upper(), PATTERN, HISTORY),
                     (None, VALIDATOR, PATTERN, HISTORY),
                     (RECORD.encode('ascii'), VALIDATOR, PATTERN, HISTORY),
                     (RECORD, VALIDATOR, 7, HISTORY),
                     (RECORD, VALIDATOR, PATTERN, b'history')):
            with self.subTest(args=args):
                self.assertIsNone(vrc.entry_key(*args))


class DocumentTests(unittest.TestCase):

    def test_round_trip_whatever_the_order(self):
        entries = keys(5)
        forward = vrc.encode_document(VALIDATOR, entries)
        self.assertEqual(forward, vrc.encode_document(VALIDATOR, list(reversed(entries))))
        self.assertEqual(forward, vrc.encode_document(VALIDATOR, set(entries) | {entries[0]}))
        self.assertEqual(json.loads(forward.decode('ascii'))['format'], vrc.FORMAT_VERSION)
        self.assertEqual(vrc.decode_document(forward, VALIDATOR), frozenset(entries))
        empty = vrc.encode_document(VALIDATOR, ())
        self.assertEqual(vrc.decode_document(empty, VALIDATOR), frozenset())

    def test_full_document_fits_the_declared_size(self):
        entries = keys(vrc.MAX_ENTRIES)
        self.assertEqual(vrc.MAX_ENTRIES, 50000)
        raw = vrc.encode_document(VALIDATOR, entries)
        self.assertEqual(len(raw), vrc.MAX_DOCUMENT_BYTES)
        self.assertEqual(vrc.decode_document(raw, VALIDATOR), frozenset(entries))
        self.assertIsNone(vrc.encode_document(VALIDATOR, entries + keys(1, 'more')))

    def test_refused_validator_or_keys_encode_nothing(self):
        for validator, entries in ((None, keys(2)), ('short', keys(2)),
                                   (VALIDATOR, keys(1) + ['not a key']),
                                   (VALIDATOR, keys(1) + [None]),
                                   (VALIDATOR, [keys(1)[0].upper()]),
                                   (VALIDATOR, 'abc'), (VALIDATOR, None)):
            with self.subTest(validator=validator, entries=entries):
                self.assertIsNone(vrc.encode_document(validator, entries))

    def raw(self, **fields):
        document = {'format': vrc.FORMAT_VERSION, 'validator_digest': VALIDATOR,
                    'entries': keys(2)}
        document.update(fields)
        return json.dumps(document).encode('utf-8')

    def test_malformed_documents_read_as_empty(self):
        good = vrc.encode_document(VALIDATOR, keys(2))
        self.assertEqual(len(vrc.decode_document(good, VALIDATOR)), 2)
        listed = keys(2)
        cases = {
            'not json': b'not json',
            'not utf-8': b'\xff\xfe',
            'empty bytes': b'',
            'text not bytes': good.decode('ascii'),
            'none': None,
            'list': json.dumps(listed).encode('utf-8'),
            'missing field': json.dumps({'format': 1, 'entries': listed}).encode('utf-8'),
            'extra field': self.raw(extra=1),
            'other format number': self.raw(format=vrc.FORMAT_VERSION + 1),
            'format as text': self.raw(format=str(vrc.FORMAT_VERSION)),
            'format as bool': self.raw(format=True),
            'format as float': self.raw(format=float(vrc.FORMAT_VERSION)),
            'other validator': self.raw(validator_digest=OTHER_VALIDATOR),
            'entries not a list': self.raw(entries={listed[0]: 1}),
            'entry upper case': self.raw(entries=[listed[0].upper()]),
            'entry too short': self.raw(entries=[listed[0][:63]]),
            'entry not text': self.raw(entries=[1]),
            'entry repeated': self.raw(entries=[listed[0], listed[0]]),
            'repeated json key': good.replace(b'{"entries"', b'{"format":1,"entries"', 1),
            'nan': good.replace(b'"format":1', b'"format":NaN', 1),
            'oversized': good + b' ' * (vrc.MAX_DOCUMENT_BYTES - len(good) + 1),
            'deep nesting': b'[' * (vrc.MAX_DOCUMENT_BYTES // 2),
        }
        for label, raw in cases.items():
            with self.subTest(label):
                self.assertEqual(vrc.decode_document(raw, VALIDATOR), frozenset())
        self.assertEqual(vrc.decode_document(good, OTHER_VALIDATOR), frozenset())
        self.assertEqual(vrc.decode_document(good, None), frozenset())

    def test_more_entries_than_the_bound_read_as_empty(self):
        with mock.patch.object(vrc, 'MAX_ENTRIES', 2):
            self.assertEqual(vrc.decode_document(self.raw(entries=keys(3)), VALIDATOR),
                             frozenset())
            self.assertEqual(vrc.decode_document(self.raw(entries=keys(2)), VALIDATOR),
                             frozenset(keys(2)))


class MergeTests(unittest.TestCase):

    def test_join_keeps_to_the_bound(self):
        stored, new = keys(2, 'stored'), keys(2, 'new')
        with mock.patch.object(vrc, 'MAX_ENTRIES', 4):
            self.assertEqual(vrc.merge_entries(stored, new), frozenset(stored + new))
            self.assertEqual(vrc.merge_entries(stored + keys(1, 'more'), new), frozenset(new))
            self.assertEqual(vrc.merge_entries(stored, keys(5, 'new')), frozenset())
            self.assertEqual(vrc.merge_entries(stored + ['not a key'], new + [None]),
                             frozenset(stored + new))
            for stored_count in range(6):
                for new_count in range(6):
                    merged = vrc.merge_entries(keys(stored_count, 's'), keys(new_count, 'n'))
                    self.assertLessEqual(len(merged), 4)


class ModuleImportTests(unittest.TestCase):

    def test_imports_only_the_standard_library(self):
        tree = ast.parse(Path(vrc.__file__).read_text(encoding='utf-8'))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                imported.add(node.module.split('.')[0])
            elif isinstance(node, ast.Import):
                imported.update(alias.name.split('.')[0] for alias in node.names)
        self.assertEqual(imported, {'hashlib', 'json', 'os', 'pathlib', 're', 'stat', 'struct'})


if __name__ == '__main__':
    unittest.main()
