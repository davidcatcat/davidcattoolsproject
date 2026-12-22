"""#2793: npm/vendor_yaml.py vendors only pure-Python PyYAML.

Every archive here is tiny, synthetic and built in a temporary directory. No
real PyYAML archive is downloaded, nothing uses the network or pip, and no
archive content is imported or executed.
"""

import contextlib
import hashlib
import importlib.util
import io
import stat
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path


_SCRIPT = Path(__file__).resolve().parents[1] / 'npm' / 'vendor_yaml.py'
_SPEC = importlib.util.spec_from_file_location('npm_vendor_yaml', _SCRIPT)
vy = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(vy)


SDIST_ROOT = 'pyyaml-6.0.2'
WHEEL_INFO = 'PyYAML-6.0.2.dist-info'
EXPECTED = ['yaml/LICENSE', 'yaml/__init__.py', 'yaml/loader.py']
# Raising on import shows that the helper never executes archive content.
INIT = b'raise AssertionError("archive content was executed")\n'
LOADER = b'LOADER = "synthetic"\n'
LICENSE = b'synthetic license text\n'


def metadata(version='6.0.2', name='PyYAML'):
    return ('Metadata-Version: 2.1\nName: %s\nVersion: %s\n\nbody\n'
            % (name, version)).encode('utf-8')


def sdist_files(version='6.0.2'):
    root = SDIST_ROOT + '/'
    return {
        root + 'PKG-INFO': metadata(version),
        root + 'LICENSE': LICENSE,
        root + 'setup.py': INIT,
        root + 'lib/yaml/__init__.py': INIT,
        root + 'lib/yaml/loader.py': LOADER,
        root + 'lib/yaml/_yaml.c': b'/* synthetic */\n',
        root + 'lib/yaml/_yaml.cpython-39.so': b'synthetic binary\n',
        root + 'lib/yaml/_yaml.pyd': b'synthetic binary\n',
        root + 'lib/yaml/loader.pyc': b'synthetic bytecode\n',
        root + 'lib/_yaml/__init__.py': INIT,
        root + 'yaml/_yaml.pyx': b'# synthetic\n',
        root + 'yaml/_yaml.h': b'/* synthetic */\n',
        root + 'ext/helper.py': INIT,
    }


def wheel_files(version='6.0.2'):
    return {
        'yaml/__init__.py': INIT,
        'yaml/loader.py': LOADER,
        'yaml/_yaml.cpython-39.so': b'synthetic binary\n',
        'yaml/_yaml.pyd': b'synthetic binary\n',
        'yaml/loader.pyc': b'synthetic bytecode\n',
        '_yaml/__init__.py': INIT,
        'other/__init__.py': INIT,
        WHEEL_INFO + '/METADATA': metadata(version),
        WHEEL_INFO + '/LICENSE': LICENSE,
        WHEEL_INFO + '/RECORD': b'',
    }


def tar_member(name, kind=tarfile.REGTYPE, link=''):
    member = tarfile.TarInfo(name)
    member.type = kind
    member.linkname = link
    return member


def zip_member(name, file_type):
    member = zipfile.ZipInfo(name)
    member.create_system = 3
    member.external_attr = (file_type | 0o644) << 16
    return member


class _Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.vendor = self.root / 'package' / 'python' / '_vendor'

    def make_sdist(self, files=None, extra=()):
        path = self.root / 'pyyaml-6.0.2.tar.gz'
        with tarfile.open(str(path), 'w:gz') as archive:
            directory = tar_member(SDIST_ROOT, tarfile.DIRTYPE)
            archive.addfile(directory)
            for name, content in (sdist_files() if files is None else files).items():
                member = tar_member(name)
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
            for member in extra:
                archive.addfile(member)
        return path

    def make_wheel(self, files=None, extra=()):
        path = self.root / 'PyYAML-6.0.2-py3-none-any.whl'
        with zipfile.ZipFile(str(path), 'w') as archive:
            for name, content in (wheel_files() if files is None else files).items():
                archive.writestr(name, content)
            for member in extra:
                archive.writestr(member, b'' if member.is_dir() else b'synthetic')
        return path

    def run_vendor(self, path, digest=None):
        if digest is None:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return vy.vendor_yaml(path, digest, self.vendor)

    def written(self):
        return sorted(path.relative_to(self.vendor).as_posix()
                      for path in self.vendor.rglob('*') if path.is_file())

    def assertRefused(self, code, path, digest=None):
        with self.assertRaises(vy.VendorRefused) as raised:
            self.run_vendor(path, digest)
        self.assertEqual(raised.exception.code, code)

    def assertRefusedWithoutOutput(self, code, path, digest=None):
        self.assertRefused(code, path, digest)
        self.assertFalse(self.vendor.exists())


class CorrectArchiveTests(_Case):
    def assertVendored(self, path):
        self.assertEqual(self.run_vendor(path), EXPECTED)
        self.assertEqual(self.written(), EXPECTED)
        self.assertEqual((self.vendor / 'yaml' / '__init__.py').read_bytes(), INIT)
        self.assertEqual((self.vendor / 'yaml' / 'loader.py').read_bytes(), LOADER)
        self.assertEqual((self.vendor / 'yaml' / 'LICENSE').read_bytes(), LICENSE)
        self.assertEqual([item.name for item in self.vendor.iterdir()], ['yaml'])

    def test_source_archive(self):
        self.assertVendored(self.make_sdist())

    def test_wheel(self):
        self.assertVendored(self.make_wheel())

    def test_wheel_license_in_licenses_directory(self):
        files = wheel_files()
        files[WHEEL_INFO + '/licenses/LICENSE'] = files.pop(WHEEL_INFO + '/LICENSE')
        self.assertVendored(self.make_wheel(files))

    def test_missing_license_is_refused(self):
        sdist = sdist_files()
        del sdist[SDIST_ROOT + '/LICENSE']
        wheel = wheel_files()
        del wheel[WHEEL_INFO + '/LICENSE']
        for make, files in ((self.make_sdist, sdist), (self.make_wheel, wheel)):
            with self.subTest(make=make.__name__):
                self.vendor = self.root / make.__name__ / '_vendor'
                self.assertRefusedWithoutOutput('LICENSE_MISSING', make(files))

    def test_existing_empty_vendor_directory_and_uppercase_digest(self):
        self.vendor.mkdir(parents=True)
        path = self.make_wheel()
        digest = hashlib.sha256(path.read_bytes()).hexdigest().upper()
        self.assertEqual(self.run_vendor(path, digest), EXPECTED)


class HashTests(_Case):
    def test_hash_mismatch(self):
        for make in (self.make_sdist, self.make_wheel):
            with self.subTest(make=make.__name__):
                self.assertRefusedWithoutOutput(
                    'ARCHIVE_SHA256_MISMATCH', make(), '0' * 64)

    def test_hash_is_checked_before_the_archive_is_parsed(self):
        path = self.root / 'broken.tar.gz'
        path.write_bytes(b'not an archive')
        self.assertRefusedWithoutOutput('ARCHIVE_SHA256_MISMATCH', path, '0' * 64)
        self.assertRefusedWithoutOutput('ARCHIVE_INVALID', path)

    def test_broken_wheel(self):
        path = self.root / 'broken.whl'
        path.write_bytes(b'not an archive')
        self.assertRefusedWithoutOutput('ARCHIVE_INVALID', path)

    def test_malformed_expected_digest(self):
        path = self.make_wheel()
        for digest in ('', '0' * 63, '0' * 65, 'g' * 64):
            with self.subTest(digest=digest):
                self.assertRefusedWithoutOutput('EXPECTED_SHA256_INVALID', path, digest)

    def test_unsupported_and_missing_archive(self):
        other = self.root / 'pyyaml.zip'
        other.write_bytes(b'synthetic')
        self.assertRefusedWithoutOutput('ARCHIVE_TYPE_UNSUPPORTED', other)
        self.assertRefusedWithoutOutput(
            'ARCHIVE_UNREADABLE', self.root / 'absent.whl', '0' * 64)


class UnsafeMemberTests(_Case):
    TRAVERSAL = (
        '/synthetic-absolute/evil.py',
        '../evil.py',
        SDIST_ROOT + '/lib/yaml/../../../evil.py',
        'yaml/../../evil.py',
        'yaml/..',
        '..\\evil.py',
        'C:/evil.py',
    )

    def test_source_archive_path_traversal(self):
        for name in self.TRAVERSAL:
            with self.subTest(name=name):
                path = self.make_sdist(extra=[tar_member(name)])
                self.assertRefusedWithoutOutput('UNSAFE_MEMBER_PATH', path)

    def test_wheel_path_traversal(self):
        for name in self.TRAVERSAL:
            with self.subTest(name=name):
                path = self.make_wheel(extra=[zip_member(name, stat.S_IFREG)])
                self.assertRefusedWithoutOutput('UNSAFE_MEMBER_PATH', path)

    def test_source_archive_links(self):
        name = SDIST_ROOT + '/lib/yaml/linked.py'
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
            with self.subTest(kind=kind):
                link = tar_member(name, kind, SDIST_ROOT + '/lib/yaml/loader.py')
                self.assertRefusedWithoutOutput(
                    'LINK_MEMBER', self.make_sdist(extra=[link]))

    def test_wheel_symlink(self):
        for name in ('yaml/linked.py', 'other/linked'):
            with self.subTest(name=name):
                path = self.make_wheel(extra=[zip_member(name, stat.S_IFLNK)])
                self.assertRefusedWithoutOutput('LINK_MEMBER', path)

    def test_source_archive_special_members(self):
        name = SDIST_ROOT + '/lib/yaml/special.py'
        for kind in (tarfile.CHRTYPE, tarfile.BLKTYPE, tarfile.FIFOTYPE):
            with self.subTest(kind=kind):
                path = self.make_sdist(extra=[tar_member(name, kind)])
                self.assertRefusedWithoutOutput('SPECIAL_MEMBER', path)

    def test_wheel_special_members(self):
        for file_type in (stat.S_IFCHR, stat.S_IFBLK, stat.S_IFIFO, stat.S_IFSOCK):
            with self.subTest(file_type=file_type):
                path = self.make_wheel(
                    extra=[zip_member('yaml/special.py', file_type)])
                self.assertRefusedWithoutOutput('SPECIAL_MEMBER', path)

    def test_wheel_directory_type_on_a_file_entry(self):
        files = wheel_files()
        del files['yaml/loader.py']
        unix = zip_member('yaml/loader.py', stat.S_IFDIR)
        # MS-DOS directory attribute only, with no Unix file type recorded.
        dos = zip_member('yaml/loader.py', 0)
        dos.external_attr |= 0x10
        for label, member in (('unix', unix), ('dos', dos)):
            with self.subTest(label=label):
                path = self.make_wheel(files, extra=[member])
                self.assertRefusedWithoutOutput('SPECIAL_MEMBER', path)

    def test_wheel_non_directory_type_on_a_directory_entry(self):
        for file_type in (stat.S_IFREG, stat.S_IFCHR, stat.S_IFIFO):
            with self.subTest(file_type=file_type):
                path = self.make_wheel(
                    extra=[zip_member('yaml/special.py/', file_type)])
                self.assertRefusedWithoutOutput('SPECIAL_MEMBER', path)

    def test_wheel_consistent_directory_entries_are_not_written(self):
        typed = zip_member('yaml/typed.py/', stat.S_IFDIR)
        typed.external_attr |= 0x10
        untyped = zip_member('yaml/untyped.py/', 0)
        path = self.make_wheel(extra=[typed, untyped])
        self.assertEqual(self.run_vendor(path), EXPECTED)
        self.assertEqual(self.written(), EXPECTED)

    def test_duplicate_member(self):
        duplicate = tar_member(SDIST_ROOT + '/lib/yaml/loader.py')
        self.assertRefusedWithoutOutput(
            'DUPLICATE_MEMBER', self.make_sdist(extra=[duplicate]))


class ContentTests(_Case):
    def test_c_extension_only_source_archive(self):
        root = SDIST_ROOT + '/'
        files = {
            root + 'PKG-INFO': metadata(),
            root + 'LICENSE': LICENSE,
            root + 'lib/yaml/_yaml.c': b'/* synthetic */\n',
            root + 'lib/yaml/_yaml.cpython-39.so': b'synthetic binary\n',
            root + 'lib/_yaml/__init__.py': INIT,
        }
        self.assertRefusedWithoutOutput(
            'NO_PURE_PYTHON_PACKAGE', self.make_sdist(files))

    def test_c_extension_only_wheel(self):
        files = {
            'yaml/_yaml.cpython-39.so': b'synthetic binary\n',
            'yaml/_yaml.pyd': b'synthetic binary\n',
            '_yaml/__init__.py': INIT,
            WHEEL_INFO + '/METADATA': metadata(),
            WHEEL_INFO + '/LICENSE': LICENSE,
        }
        self.assertRefusedWithoutOutput(
            'NO_PURE_PYTHON_PACKAGE', self.make_wheel(files))

    def test_no_pure_python_package_without_license(self):
        root = SDIST_ROOT + '/'
        sdist = {
            root + 'PKG-INFO': metadata(),
            root + 'lib/yaml/_yaml.c': b'/* synthetic */\n',
        }
        wheel = {
            'yaml/_yaml.cpython-39.so': b'synthetic binary\n',
            WHEEL_INFO + '/METADATA': metadata(),
        }
        for make, files in ((self.make_sdist, sdist), (self.make_wheel, wheel)):
            with self.subTest(make=make.__name__):
                self.assertRefusedWithoutOutput(
                    'NO_PURE_PYTHON_PACKAGE', make(files))

    def test_out_of_range_version(self):
        for version in ('5.4.1', '7', '7.0', '7.0rc1', '6.0b1', '60.0', '',
                        '5.4.1+local', '7+local', '7.0.post1', '1!6.0',
                        '6.1rc1', '6.1.dev1', '6.1.post1.dev1', '6.1rc1+local',
                        '6.1+', '6.1+local..1', '6.1+_local', '6.1 local'):
            for make, files in ((self.make_sdist, sdist_files),
                                (self.make_wheel, wheel_files)):
                with self.subTest(version=version, make=make.__name__):
                    self.assertRefusedWithoutOutput(
                        'VERSION_OUT_OF_RANGE', make(files(version)))

    def test_in_range_versions(self):
        versions = (
            '6', '6.0', '6.99.1', '6.0.post1',
            # Local labels, including the review reproduction 6.1+local.
            '6.1+local', '6+local', '6.0+Local.1-x_2', '6.0.post1+local',
            # Other PEP 440 spellings of in-range final and post releases.
            'v6.0', '0!6.0', '06.0', '6.0-1', '6.0.POST1', '6.0post',
            '6.0_rev_2', '6.0r3',
        )
        for index, version in enumerate(versions):
            for make, files in ((self.make_sdist, sdist_files),
                                (self.make_wheel, wheel_files)):
                with self.subTest(version=version, make=make.__name__):
                    self.vendor = (
                        self.root / str(index) / make.__name__ / '_vendor')
                    self.assertEqual(
                        self.run_vendor(make(files(version))), EXPECTED)

    def test_missing_metadata(self):
        sdist = sdist_files()
        del sdist[SDIST_ROOT + '/PKG-INFO']
        wheel = wheel_files()
        del wheel[WHEEL_INFO + '/METADATA']
        for make, files in ((self.make_sdist, sdist), (self.make_wheel, wheel)):
            with self.subTest(make=make.__name__):
                self.assertRefusedWithoutOutput('METADATA_MISSING', make(files))

    def test_other_project(self):
        files = wheel_files()
        files[WHEEL_INFO + '/METADATA'] = metadata(name='other')
        self.assertRefusedWithoutOutput(
            'PROJECT_NAME_MISMATCH', self.make_wheel(files))

    def test_ambiguous_layout(self):
        sdist = sdist_files()
        sdist['second-root/file.py'] = LOADER
        wheel = wheel_files()
        wheel['other-1.0.dist-info/METADATA'] = metadata()
        for make, files in ((self.make_sdist, sdist), (self.make_wheel, wheel)):
            with self.subTest(make=make.__name__):
                self.assertRefusedWithoutOutput(
                    'ARCHIVE_LAYOUT_INVALID', make(files))


class VendorDirectoryTests(_Case):
    def test_non_empty_output_is_refused_and_untouched(self):
        self.vendor.mkdir(parents=True)
        existing = self.vendor / 'existing.txt'
        existing.write_bytes(b'keep')
        for make in (self.make_sdist, self.make_wheel):
            with self.subTest(make=make.__name__):
                self.assertRefused('VENDOR_DIR_NOT_EMPTY', make())
                self.assertEqual(self.written(), ['existing.txt'])
                self.assertEqual(existing.read_bytes(), b'keep')

    def test_output_that_is_a_file(self):
        self.vendor.parent.mkdir(parents=True)
        self.vendor.write_bytes(b'keep')
        self.assertRefused('VENDOR_DIR_INVALID', self.make_wheel())
        self.assertEqual(self.vendor.read_bytes(), b'keep')

    def test_output_with_another_name(self):
        self.vendor = self.root / 'package' / 'python'
        self.assertRefusedWithoutOutput(
            'VENDOR_DIR_NAME_INVALID', self.make_wheel())


class CommandLineTests(_Case):
    def run_main(self, path, digest):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = vy.main([str(path), '--sha256', digest,
                            '--vendor-dir', str(self.vendor)])
        return code, out.getvalue(), err.getvalue()

    def test_success_prints_written_paths(self):
        path = self.make_sdist()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        code, out, err = self.run_main(path, digest)
        self.assertEqual((code, out.splitlines(), err), (0, EXPECTED, ''))
        self.assertEqual(self.written(), EXPECTED)

    def test_refusal_prints_the_fixed_code(self):
        code, out, err = self.run_main(self.make_wheel(), '0' * 64)
        self.assertEqual((code, out, err), (1, '', 'ARCHIVE_SHA256_MISMATCH\n'))
        self.assertFalse(self.vendor.exists())


if __name__ == '__main__':
    unittest.main()
