#!/usr/bin/env python3
"""Release-build helper: vendor pure-Python PyYAML into the npm package (#2793).

The release operator supplies a PyYAML source archive (``.tar.gz``) or wheel
(``.whl``) and its expected sha256. Only the ``.py`` files of the ``yaml``
package, plus the required archive license file, are written under the
output package's ``python/_vendor`` directory.

Standard library only. No network, no pip, and nothing from the archive is
imported or executed. Every check finishes before the first file is written.
"""

import argparse
import email.parser
import hashlib
import io
import re
import stat
import sys
import tarfile
import zipfile
import zlib
from pathlib import Path


_VENDOR_DIR_NAME = '_vendor'
# MS-DOS directory attribute in the low byte of a zip external_attr.
_DOS_DIRECTORY = 0x10
_SHA256 = re.compile(r'[0-9a-fA-F]{64}')
# PyYAML>=6.0,<7 as declared in pyproject.toml, in any PEP 440 spelling: epoch
# zero, major release 6, an optional post release and an optional local label
# (ignored by that range). Pre-releases and development releases are refused,
# as PEP 440 excludes them from a range by default.
_VERSION = re.compile(
    r'v?(?:0+!)?0*6(?:\.[0-9]+)*'
    r'(?:-[0-9]+|[-_.]?(?:post|rev|r)[-_.]?[0-9]*)?'
    r'(?:\+[a-z0-9]+(?:[-_.][a-z0-9]+)*)?',
    re.IGNORECASE | re.ASCII)
_ARCHIVE_ERRORS = (tarfile.TarError, zipfile.BadZipFile, zlib.error, EOFError,
                   OSError, ValueError, RuntimeError, NotImplementedError)


class VendorRefused(Exception):
    """A refusal. ``code`` is a fixed name; no archive content is repeated."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _check_member_name(name):
    parts = name.split('/')
    # An empty first part is an absolute path. Backslash and colon cover the
    # Windows separator, drive prefixes and alternate data streams.
    if ('\\' in name or ':' in name or '\0' in name
            or any(part in ('', '.', '..') for part in parts)):
        raise VendorRefused('UNSAFE_MEMBER_PATH')


def _add_file(files, name, content):
    if name in files:
        raise VendorRefused('DUPLICATE_MEMBER')
    files[name] = content


def _read_tar(data):
    """Return ``(all member names, {regular file name: bytes})``."""
    names, files = [], {}
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
        for member in archive.getmembers():
            _check_member_name(member.name)
            if member.issym() or member.islnk():
                raise VendorRefused('LINK_MEMBER')
            names.append(member.name)
            if member.isdir():
                continue
            if not member.isreg() or member.issparse():
                raise VendorRefused('SPECIAL_MEMBER')
            _add_file(files, member.name, archive.extractfile(member).read())
    return names, files


def _read_wheel(data):
    """Return ``(all member names, {regular file name: bytes})``."""
    names, files = [], {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for member in archive.infolist():
            # zipfile may rewrite a stored name; refuse rather than guess.
            if member.filename != member.orig_filename:
                raise VendorRefused('UNSAFE_MEMBER_PATH')
            is_dir = member.filename.endswith('/')
            name = member.filename[:-1] if is_dir else member.filename
            _check_member_name(name)
            # Unix file type bits; zero means the writer recorded none.
            kind = stat.S_IFMT(member.external_attr >> 16)
            if kind == stat.S_IFLNK:
                raise VendorRefused('LINK_MEMBER')
            # The trailing slash and the recorded type must agree.
            if kind not in (0, stat.S_IFDIR if is_dir else stat.S_IFREG):
                raise VendorRefused('SPECIAL_MEMBER')
            if not is_dir and member.external_attr & _DOS_DIRECTORY:
                raise VendorRefused('SPECIAL_MEMBER')
            names.append(name)
            if not is_dir:
                _add_file(files, name, archive.read(member))
    return names, files


def _check_metadata(content):
    if content is None:
        raise VendorRefused('METADATA_MISSING')
    try:
        text = content.decode('utf-8')
    except UnicodeDecodeError:
        raise VendorRefused('METADATA_INVALID') from None
    headers = email.parser.HeaderParser().parsestr(text)
    project = headers.get_all('Name', [])
    version = headers.get_all('Version', [])
    if len(project) != 1 or len(version) != 1:
        raise VendorRefused('METADATA_INVALID')
    if project[0].strip().lower() != 'pyyaml':
        raise VendorRefused('PROJECT_NAME_MISMATCH')
    if not _VERSION.fullmatch(version[0].strip()):
        raise VendorRefused('VERSION_OUT_OF_RANGE')


def _select(names, files, is_wheel):
    """Check layout and metadata; return ``{output relative path: bytes}``."""
    if is_wheel:
        info_dirs = {name.split('/')[0] for name in names
                     if name.split('/')[0].endswith('.dist-info')}
        if len(info_dirs) != 1:
            raise VendorRefused('ARCHIVE_LAYOUT_INVALID')
        info = info_dirs.pop()
        metadata = info + '/METADATA'
        package = 'yaml/'
        licenses = (info + '/licenses/LICENSE', info + '/LICENSE')
    else:
        roots = {name.split('/')[0] for name in names}
        if len(roots) != 1:
            raise VendorRefused('ARCHIVE_LAYOUT_INVALID')
        root = roots.pop()
        metadata = root + '/PKG-INFO'
        package = root + '/lib/yaml/'
        licenses = (root + '/LICENSE',)
    _check_metadata(files.get(metadata))
    selected = {'yaml/' + name[len(package):]: content
                for name, content in files.items()
                if name.startswith(package) and name.endswith('.py')}
    if 'yaml/__init__.py' not in selected:
        raise VendorRefused('NO_PURE_PYTHON_PACKAGE')
    for name in licenses:
        if name in files:
            selected['yaml/LICENSE'] = files[name]
            break
    else:
        raise VendorRefused('LICENSE_MISSING')
    return selected


def _check_vendor_dir(target):
    if target.name != _VENDOR_DIR_NAME:
        raise VendorRefused('VENDOR_DIR_NAME_INVALID')
    try:
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            raise VendorRefused('VENDOR_DIR_INVALID')
        if target.is_dir() and any(target.iterdir()):
            raise VendorRefused('VENDOR_DIR_NOT_EMPTY')
    except OSError:
        raise VendorRefused('VENDOR_DIR_INVALID') from None


def vendor_yaml(archive_path, expected_sha256, vendor_dir):
    """Write the pure-Python ``yaml`` package from a pinned PyYAML archive.

    Return the sorted list of written paths, relative to ``vendor_dir`` and
    separated by ``/``. Raise :class:`VendorRefused` on any refusal. A write
    failure can leave partial output, which a later run refuses as non-empty.
    """
    archive_path = Path(archive_path)
    target = Path(vendor_dir)
    if archive_path.name.endswith('.whl'):
        is_wheel = True
    elif archive_path.name.endswith('.tar.gz'):
        is_wheel = False
    else:
        raise VendorRefused('ARCHIVE_TYPE_UNSUPPORTED')
    if not _SHA256.fullmatch(expected_sha256):
        raise VendorRefused('EXPECTED_SHA256_INVALID')
    _check_vendor_dir(target)
    try:
        # Read once: the bytes that are hashed are the bytes that are parsed.
        data = archive_path.read_bytes()
    except OSError:
        raise VendorRefused('ARCHIVE_UNREADABLE') from None
    if hashlib.sha256(data).hexdigest() != expected_sha256.lower():
        raise VendorRefused('ARCHIVE_SHA256_MISMATCH')
    try:
        names, files = (_read_wheel if is_wheel else _read_tar)(data)
    except _ARCHIVE_ERRORS:
        raise VendorRefused('ARCHIVE_INVALID') from None
    selected = _select(names, files, is_wheel)
    written = sorted(selected)
    try:
        target.mkdir(parents=True, exist_ok=True)
        for relative in written:
            destination = target.joinpath(*relative.split('/'))
            destination.parent.mkdir(parents=True, exist_ok=True)
            with open(destination, 'xb') as stream:
                stream.write(selected[relative])
    except (OSError, ValueError):
        raise VendorRefused('VENDOR_WRITE_FAILED') from None
    return written


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Vendor pure-Python PyYAML from a pinned local archive.')
    parser.add_argument('archive', help='PyYAML .tar.gz or .whl file')
    parser.add_argument('--sha256', required=True,
                        help='expected sha256 of the archive')
    parser.add_argument('--vendor-dir', required=True,
                        help='empty or absent python/_vendor output directory')
    args = parser.parse_args(argv)
    try:
        written = vendor_yaml(args.archive, args.sha256, args.vendor_dir)
    except VendorRefused as refusal:
        print(refusal.code, file=sys.stderr)
        return 1
    for relative in written:
        print(relative)
    return 0


if __name__ == '__main__':
    sys.exit(main())
