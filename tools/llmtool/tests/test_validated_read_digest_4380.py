"""#4380 piece 4a: validator digest for the validated-read cache.

Injected inputs and small temporary source trees only; the real package
tree is never hashed. No timing assertion, no subprocess, no network.
"""

import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import validated_read_digest as vrd

PY = '3.9.6 (synthetic build)'
UNI = '13.0.0'
RULES = {'repair_claims_per_family_max': '3', 'other_limit': '7'}
FILES = {
    '__init__.py': b'',
    'alpha.py': b'VALUE = 1\n',
    'sub/__init__.py': b'',
    'sub/beta.py': b'def beta():\n    return 2\n',
}


class ValidatorDigestTests(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='vrd-4380-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def tree(self, name, files=FILES, order=None):
        root = self.tmp / name
        root.mkdir()
        for rel in order or sorted(files):
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(files[rel])
        return root

    def digest(self, root, rules=RULES, py=PY, uni=UNI):
        return vrd.validator_digest(root, rules, py, uni)

    def test_equal_inputs_give_equal_fixed_length_hex(self):
        first = self.digest(self.tree('a'))
        self.assertRegex(first, r'\A[0-9a-f]{64}\Z')
        self.assertEqual(first, self.digest(self.tree('a2')))
        reverse = self.tree('b', order=sorted(FILES, reverse=True))
        self.assertEqual(first, self.digest(reverse))
        self.assertEqual(first, self.digest(str(self.tree('c'))))

    def test_each_named_change_gives_a_different_digest(self):
        base = self.digest(self.tree('base'))
        changed_byte = dict(FILES, **{'alpha.py': b'VALUE = 2\n'})
        added = dict(FILES, **{'gamma.py': b''})
        removed = {k: v for k, v in FILES.items() if k != 'sub/beta.py'}
        moved = {k: v for k, v in FILES.items() if k != 'sub/beta.py'}
        moved['beta.py'] = FILES['sub/beta.py']
        variants = {
            'one byte': self.digest(self.tree('byte', changed_byte)),
            'file added': self.digest(self.tree('added', added)),
            'file removed': self.digest(self.tree('removed', removed)),
            'file moved': self.digest(self.tree('moved', moved)),
            'rule value': self.digest(self.tree('rv'),
                                      dict(RULES, other_limit='8')),
            'rule name': self.digest(self.tree('rn'),
                                     {'renamed_limit': '7',
                                      'repair_claims_per_family_max': '3'}),
            'rule added': self.digest(self.tree('ra'), dict(RULES, extra='1')),
            'rule removed': self.digest(self.tree('rr'), {'other_limit': '7'}),
            'python version': self.digest(self.tree('py'), py='3.12.1'),
            'unicode version': self.digest(self.tree('uni'), uni='15.1.0'),
        }
        with mock.patch.object(vrd, 'FORMAT_VERSION', vrd.FORMAT_VERSION + 1):
            variants['format number'] = self.digest(self.tree('fmt'))
        for label, value in variants.items():
            with self.subTest(label):
                self.assertIsNotNone(value)
                self.assertNotEqual(value, base)
        self.assertEqual(len(set(variants.values())), len(variants))

    def test_compiled_cache_files_do_not_count(self):
        root = self.tree('cached')
        before = self.digest(root)
        (root / 'alpha.pyc').write_bytes(b'\x00compiled')
        (root / '__pycache__').mkdir()
        (root / '__pycache__' / 'alpha.cpython-39.pyc').write_bytes(b'\x00c')
        self.assertEqual(before, self.digest(root))

    def test_rule_order_and_absent_rules(self):
        root = self.tree('rules')
        forward = self.digest(root, dict(sorted(RULES.items())))
        backward = self.digest(root, dict(sorted(RULES.items(), reverse=True)))
        self.assertEqual(forward, backward)
        none = self.digest(root, None)
        self.assertEqual(none, self.digest(root, {}))
        self.assertNotEqual(none, self.digest(root, {'other_limit': '7'}))

    def test_missing_root_gives_none_without_raising(self):
        self.assertIsNone(self.digest(self.tmp / 'absent'))
        not_a_dir = self.tmp / 'file.py'
        not_a_dir.write_bytes(b'')
        self.assertIsNone(self.digest(not_a_dir))

    def test_unreadable_root_or_source_gives_none_without_raising(self):
        root = self.tree('locked')
        source = root / 'alpha.py'
        source.chmod(0)
        self.addCleanup(source.chmod, stat.S_IRUSR | stat.S_IWUSR)
        if os.access(str(source), os.R_OK):
            self.skipTest('permission bits are not enforced for this user')
        self.assertIsNone(self.digest(root))
        source.chmod(stat.S_IRUSR | stat.S_IWUSR)
        sub = root / 'sub'
        sub.chmod(0)
        self.addCleanup(sub.chmod, stat.S_IRWXU)
        self.assertIsNone(self.digest(root))

    def test_default_root_is_worked_out_once_per_process(self):
        root = self.tree('default')
        with mock.patch.object(vrd, '_PACKAGE_ROOT', str(root)), \
                mock.patch.dict(vrd._MEMO, clear=True):
            first = vrd.validator_digest(None, RULES, PY, UNI)
            (root / 'alpha.py').write_bytes(b'VALUE = 3\n')
            self.assertEqual(first, vrd.validator_digest(None, RULES, PY, UNI))
            self.assertEqual(first, self.digest(self.tree('same')))
            self.assertNotEqual(first, self.digest(root))


if __name__ == '__main__':
    unittest.main()
