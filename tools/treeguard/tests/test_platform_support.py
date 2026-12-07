"""Tests for ``treeguard.platform_support`` (Issue #2787 R0).

The module under test is pure: it performs no file, process, network or
environment access, so the tests exercise it directly with plain inputs
and never write anything outside a temporary directory (in fact they
write nothing at all).  Discovery is standard ``unittest`` discovery of
``tools/treeguard/tests``.

No credential-shaped string (password-, API-key-, token-shaped or
otherwise) appears in this file or in any input passed to the module.
"""

import sys
import unittest
from pathlib import Path

_TREEGUARD_ROOT = Path(__file__).resolve().parent.parent
if str(_TREEGUARD_ROOT) not in sys.path:
    sys.path.insert(0, str(_TREEGUARD_ROOT))

import treeguard.platform_support as ps  # noqa: E402


class SupportedTest(unittest.TestCase):
    """macOS and Linux with a local filesystem for both locations."""

    def test_macos_apfs_is_supported(self):
        self.assertEqual(ps.check_support('Darwin', 'apfs', 'apfs'), [])

    def test_macos_ext4_on_both_is_supported(self):
        self.assertEqual(ps.check_support('Darwin', 'ext4', 'ext4'), [])

    def test_linux_ext4_is_supported(self):
        self.assertEqual(ps.check_support('Linux', 'ext4', 'ext4'), [])

    def test_linux_xfs_is_supported(self):
        self.assertEqual(ps.check_support('Linux', 'xfs', 'xfs'), [])

    def test_mixed_local_types_are_supported(self):
        self.assertEqual(ps.check_support('Linux', 'btrfs', 'zfs'), [])

    def test_case_and_whitespace_do_not_affect_local_match(self):
        self.assertEqual(
            ps.check_support('linux', '  EXT4  ', 'Xfs'), [])
        self.assertEqual(
            ps.check_support('Darwin', 'APFS', 'tmpfs'), [])

    def test_every_documented_local_type_is_supported(self):
        for name in ('apfs', 'ext4', 'ext3', 'ext2', 'xfs', 'btrfs',
                     'f2fs', 'zfs', 'overlayfs', 'tmpfs', 'ramfs'):
            with self.subTest(type=name):
                self.assertEqual(
                    ps.check_support('Linux', name, name), [], name)

    def test_return_value_is_a_list_of_strings(self):
        result = ps.check_support('Darwin', 'apfs', 'nfs')
        self.assertIsInstance(result, list)
        for item in result:
            self.assertIsInstance(item, str)


class OperatingSystemTest(unittest.TestCase):
    """Every OS name other than macOS (Darwin) and Linux."""

    def test_windows_is_refused(self):
        self.assertEqual(ps.check_support('Windows', 'apfs', 'apfs'),
                         [ps.REASON_UNSUPPORTED_OS])

    def test_every_other_os_name_gets_the_fixed_os_reason(self):
        for name in ('Windows', 'windows', 'Windows_NT', 'BSD', 'FreeBSD',
                     'OpenBSD', 'NetBSD', 'Haiku', 'Android', 'Illumos',
                     'Solaris', 'AIX', 'HP-UX', 'OS/2', 'QNX', 'Mint',
                     'MacOS'):
            with self.subTest(os=name):
                self.assertEqual(
                    ps.check_support(name, 'ext4', 'ext4'),
                    [ps.REASON_UNSUPPORTED_OS], name)

    def test_empty_os_name_is_refused_with_the_os_reason(self):
        self.assertEqual(ps.check_support('', 'ext4', 'ext4'),
                         [ps.REASON_UNSUPPORTED_OS])


class FilesystemRefusalTest(unittest.TestCase):
    """Documented network types and unknown/empty types."""

    def test_every_documented_network_type_gives_the_network_reason(self):
        expected = [
            '{0} ({1})'.format(ps.REASON_NETWORK_FILESYSTEM, loc)
            for loc in (ps._LOCATION_REPOSITORY, ps._LOCATION_WORKTREE)]
        for name in ('nfs', 'nfs3', 'nfs4', 'cifs', 'smb', 'smbfs',
                     'smb2', 'smb3', '9p', '9p2000', '9p2000.lso',
                     '9p2000.ll', 'fuse.sshfs', 'fuse.sshfs2',
                     'fuse.smb2', 'fuse.glusterfs', 'glusterfs',
                     'gluster', 'sshfs', 'sftp', 'davfs', 'webdav',
                     'webdavfs', 'ceph', 'cephfs', 'lustre', 'gfs',
                     'gfs2'):
            with self.subTest(type=name):
                # Repository location.
                self.assertEqual(
                    ps.check_support('Linux', name, 'ext4'),
                    expected[:1], name)
                # Worktree location.
                self.assertEqual(
                    ps.check_support('Linux', 'ext4', name),
                    expected[1:], name)

    def test_network_type_match_is_case_insensitive(self):
        self.assertEqual(
            ps.check_support('Linux', 'NFS4', 'EXT4'),
            [ps.REASON_NETWORK_FILESYSTEM + ' (repository)'])
        self.assertEqual(
            ps.check_support('Darwin', 'APFS', 'CIFS'),
            [ps.REASON_NETWORK_FILESYSTEM + ' (worktree)'])

    def test_unknown_type_gives_the_unknown_reason(self):
        self.assertEqual(
            ps.check_support('Linux', 'ntfs', 'ext4'),
            [ps.REASON_UNKNOWN_FILESYSTEM + ' (repository)'])
        self.assertEqual(
            ps.check_support('Darwin', 'apfs', 'fat32'),
            [ps.REASON_UNKNOWN_FILESYSTEM + ' (worktree)'])

    def test_empty_type_gives_the_unknown_reason(self):
        self.assertEqual(
            ps.check_support('Linux', '', 'ext4'),
            [ps.REASON_UNKNOWN_FILESYSTEM + ' (repository)'])
        self.assertEqual(
            ps.check_support('Linux', 'ext4', ''),
            [ps.REASON_UNKNOWN_FILESYSTEM + ' (worktree)'])

    def test_whitespace_only_type_gives_the_unknown_reason(self):
        self.assertEqual(
            ps.check_support('Linux', '   ', 'ext4'),
            [ps.REASON_UNKNOWN_FILESYSTEM + ' (repository)'])


class MultipleReasonsTest(unittest.TestCase):
    """When several problems apply, all of them are listed."""

    def test_os_repository_and_worktree_reasons_all_listed(self):
        self.assertEqual(
            ps.check_support('Windows', 'cifs', ''),
            [ps.REASON_UNSUPPORTED_OS,
             ps.REASON_NETWORK_FILESYSTEM + ' (repository)',
             ps.REASON_UNKNOWN_FILESYSTEM + ' (worktree)'])

    def test_repository_network_and_worktree_unknown(self):
        self.assertEqual(
            ps.check_support('Linux', 'nfs', 'dosfs'),
            [ps.REASON_NETWORK_FILESYSTEM + ' (repository)',
             ps.REASON_UNKNOWN_FILESYSTEM + ' (worktree)'])

    def test_repository_unknown_and_worktree_network(self):
        self.assertEqual(
            ps.check_support('Linux', 'unknownfs', 'smb3'),
            [ps.REASON_UNKNOWN_FILESYSTEM + ' (repository)',
             ps.REASON_NETWORK_FILESYSTEM + ' (worktree)'])

    def test_both_locations_network(self):
        self.assertEqual(
            ps.check_support('Linux', 'cifs', 'lustre'),
            [ps.REASON_NETWORK_FILESYSTEM + ' (repository)',
             ps.REASON_NETWORK_FILESYSTEM + ' (worktree)'])

    def test_supported_os_still_reports_filesystem_problems(self):
        self.assertEqual(
            ps.check_support('Linux', 'gfs', 'davfs'),
            [ps.REASON_NETWORK_FILESYSTEM + ' (repository)',
             ps.REASON_NETWORK_FILESYSTEM + ' (worktree)'])

    def test_unsupported_os_plus_both_networks_all_listed(self):
        # One problem per location plus the OS problem: three reasons.
        result = ps.check_support('FreeBSD', 'cephfs', 'webdavfs')
        self.assertEqual(
            result,
            [ps.REASON_UNSUPPORTED_OS,
             ps.REASON_NETWORK_FILESYSTEM + ' (repository)',
             ps.REASON_NETWORK_FILESYSTEM + ' (worktree)'])


class WrongTypeInputTest(unittest.TestCase):
    """An input of the wrong type gives one fixed reason and never
    raises."""

    def _assertInvalid(self, os_name, repo, work):
        with self.subTest(os=os_name, repo=repo, work=work):
            self.assertEqual(
                ps.check_support(os_name, repo, work),
                [ps.REASON_INVALID_INPUT])

    def test_each_position_with_each_wrong_type(self):
        bad_os_values = (None, 1, 2.0, b'darwin', ['Darwin'],
                         {'os': 'Darwin'}, object(), True)
        for value in bad_os_values:
            self._assertInvalid(value, 'ext4', 'ext4')
        for value in (None, 0, -1, 3.14, b'ext4', ['ext4'],
                      ('ext4',), {'fs': 'ext4'}, object(), False):
            self._assertInvalid('Linux', value, 'ext4')
            self._assertInvalid('Linux', 'ext4', value)

    def test_all_wrong_gives_only_the_invalid_input_reason(self):
        self.assertEqual(
            ps.check_support(1, 2, 3), [ps.REASON_INVALID_INPUT])
        self.assertEqual(
            ps.check_support(None, None, None),
            [ps.REASON_INVALID_INPUT])

    def test_never_raises_for_exotic_wrong_types(self):
        # Objects whose str() may raise must not make check_support
        # raise either.
        class Boom:
            def __str__(self):
                raise RuntimeError('no')
            def __repr__(self):
                return 'Boom()'
        for value in (Boom(), float('nan'), float('inf')):
            self.assertEqual(
                ps.check_support(value, value, value),
                [ps.REASON_INVALID_INPUT])

    def test_str_subclass_with_raising_strip_is_handled(self):
        # A str subclass passes an isinstance(str) check but may
        # override strip/lower to raise; check_support must not invoke
        # those methods and must not raise.  'linux' with local types
        # is supported, so the coercion of the OS name to a plain
        # string must preserve the value: the result is the empty
        # list (not a reason, and no exception).
        class EvilOS(str):
            def strip(self):
                raise RuntimeError('strip')
            def lower(self):
                raise RuntimeError('lower')
        self.assertEqual(
            ps.check_support(EvilOS('linux'), 'ext4', 'ext4'), [])
        # Same value, not supported: the fixed OS reason, not a raise.
        self.assertEqual(
            ps.check_support(EvilOS('android'), 'ext4', 'ext4'),
            [ps.REASON_UNSUPPORTED_OS])

    def test_str_subclass_with_raising_strip_on_filesystem(self):
        # The filesystem inputs go through the same coercion: the
        # underlying value still selects the fixed network reason.
        class EvilFS(str):
            def strip(self):
                raise RuntimeError('strip')
            def lower(self):
                raise RuntimeError('lower')
        self.assertEqual(
            ps.check_support('Linux', EvilFS('nfs'), EvilFS('ext4')),
            [ps.REASON_NETWORK_FILESYSTEM + ' (repository)'])
        self.assertEqual(
            ps.check_support('Linux', EvilFS('ext4'), EvilFS('nfs')),
            [ps.REASON_NETWORK_FILESYSTEM + ' (worktree)'])

    def test_str_subclass_with_raising_str_is_invalid_input(self):
        # A str subclass whose coercion (str(value)) raises cannot be
        # coerced to a plain string; the fixed invalid-input reason is
        # returned instead of a raise.
        class EvilCoerce(str):
            def __str__(self):
                raise RuntimeError('str')
        v = EvilCoerce('x')
        with self.subTest():
            self.assertEqual(
                ps.check_support(v, 'ext4', 'ext4'),
                [ps.REASON_INVALID_INPUT])
            self.assertEqual(
                ps.check_support('Linux', v, 'ext4'),
                [ps.REASON_INVALID_INPUT])
            self.assertEqual(
                ps.check_support('Linux', 'ext4', v),
                [ps.REASON_INVALID_INPUT])

    def test_str_subclass_with_raising_methods_never_embeds_input(self):
        class EvilFS(str):
            def strip(self):
                raise RuntimeError('strip')
        for reason in ps.check_support('Linux', EvilFS('nfs'), 'ext4'):
            self.assertNotIn('nfs', reason.lower())


class ReasonContentTest(unittest.TestCase):
    """No reason contains an input value."""

    def test_reasons_never_contain_an_input_value(self):
        inputs = (
            ('Darwin', 'apfs', 'apfs'),
            ('Linux', 'ext4', 'nfs4'),
            ('Windows', 'cifs', ''),
            ('FreeBSD', 'unknownfs', 'smb3'),
            ('macOS', 'ntfs', 'fat32'),
            ('', '', ''),
        )
        for os_name, repo_fs, work_fs in inputs:
            with self.subTest(os=os_name, repo=repo_fs, work=work_fs):
                for reason in ps.check_support(os_name, repo_fs, work_fs):
                    self.assertIsInstance(reason, str)
                    for value in (os_name, repo_fs, work_fs):
                        if value:
                            self.assertNotIn(
                                value, reason,
                                'reason {!r} embeds input {!r}'.format(
                                    reason, value))
                    lowered = reason.lower()
                    for value in (os_name, repo_fs, work_fs):
                        if value:
                            self.assertNotIn(
                                value.lower(), lowered,
                                'reason {!r} embeds input {!r}'.format(
                                    reason, value))

    def test_all_reasons_are_from_the_fixed_set(self):
        fixed = {
            ps.REASON_INVALID_INPUT,
            ps.REASON_UNSUPPORTED_OS,
            ps.REASON_NETWORK_FILESYSTEM + ' (repository)',
            ps.REASON_NETWORK_FILESYSTEM + ' (worktree)',
            ps.REASON_UNKNOWN_FILESYSTEM + ' (repository)',
            ps.REASON_UNKNOWN_FILESYSTEM + ' (worktree)',
        }
        seen = set()
        for os_name in ('Darwin', 'Linux', 'Windows', 'FreeBSD',
                        'android', 'Solaris', ''):
            for repo_fs in ('apfs', 'ext4', 'nfs', 'cifs', 'gfs2',
                            'unknownfs', '', '   ', 'NFS4'):
                for work_fs in ('apfs', 'xfs', 'nfs4', 'smb',
                                'fat32', '', 'webdavfs'):
                    for reason in ps.check_support(os_name, repo_fs,
                                                   work_fs):
                        self.assertIn(reason, fixed, reason)
                        seen.add(reason)
        # A wrong-type input is the only way to reach invalid-input.
        for reason in ps.check_support(None, 'ext4', 'ext4'):
            self.assertIn(reason, fixed, reason)
            seen.add(reason)
        # Every fixed reason is reachable.
        self.assertEqual(seen, fixed)


class DocstringTest(unittest.TestCase):
    """The module docstring documents the contract."""

    def test_docstring_documents_inputs_and_sets_and_reasons(self):
        doc = ps.__doc__
        self.assertIsInstance(doc, str)
        for token in ('os_name', 'repository_filesystem',
                      'worktree_filesystem',
                      'Darwin', 'Linux',
                      # documented local type names
                      'apfs', 'ext4', 'ext3', 'ext2', 'xfs', 'btrfs',
                      'f2fs', 'zfs', 'overlayfs', 'tmpfs', 'ramfs',
                      # documented network type names
                      'nfs', 'nfs3', 'nfs4', 'cifs', 'smb', 'smbfs',
                      'smb2', 'smb3', '9p', '9p2000', '9p2000.lso',
                      '9p2000.ll', 'fuse.sshfs', 'fuse.sshfs2',
                      'fuse.smb2', 'fuse.glusterfs', 'glusterfs',
                      'gluster', 'sshfs', 'sftp', 'davfs', 'webdav',
                      'webdavfs', 'ceph', 'cephfs', 'lustre', 'gfs',
                      'gfs2',
                      # fixed reasons
                      'invalid-input', 'unsupported-os',
                      'network-filesystem', 'unknown-filesystem'):
            self.assertIn(token, doc, token)

    def test_documented_network_set_matches_constant(self):
        doc = ps.__doc__
        for name in ps._NETWORK_FS_NAMES:
            self.assertIn(name, doc)
        for name in ps._LOCAL_FS_NAMES:
            self.assertIn(name, doc)

    def test_module_is_pure(self):
        # No import of the other TreeGuard modules, and the module
        # itself imports only from the standard library.
        self.assertFalse(hasattr(ps, '__path__'))
        source = Path(ps.__file__).read_text(encoding='utf-8')
        self.assertNotIn('import treeguard', source)
        self.assertNotIn('from treeguard', source)


if __name__ == '__main__':
    unittest.main()
