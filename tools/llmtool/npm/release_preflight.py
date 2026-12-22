"""Release preflight for one finished npm package folder.

This helper reads a finished package folder and prints one fixed code for each
finding that stops a release. When there is no finding it prints one fixed
line saying so and exits 0; otherwise it exits 1. A clean result is not a
release approval: the release itself is the Owner's decision.

The helper writes nothing, uses no network, starts no program and shows no
file content, no path outside the folder and no value from package.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

_NPM_DIR = Path(__file__).resolve().parent
if str(_NPM_DIR) not in sys.path:
    sys.path.insert(0, str(_NPM_DIR))
_LLMTOOL_ROOT = _NPM_DIR.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import artifact_manifest, npm_package_name  # noqa: E402
import pack_manifest  # noqa: E402

PACKAGE_JSON_MISSING = 'NPM_RELEASE_PACKAGE_JSON_MISSING'
PACKAGE_JSON_UNREADABLE = 'NPM_RELEASE_PACKAGE_JSON_UNREADABLE'
NAME_PLACEHOLDER = 'NPM_RELEASE_NAME_PLACEHOLDER'
VERSION_PLACEHOLDER = 'NPM_RELEASE_VERSION_PLACEHOLDER'
NAME_INVALID = 'NPM_RELEASE_NAME_INVALID'
VERSION_INVALID = 'NPM_RELEASE_VERSION_INVALID'
PRIVATE_TRUE = 'NPM_RELEASE_PRIVATE_TRUE'
LICENSE_MISSING = 'NPM_RELEASE_LICENSE_MISSING'
LICENSE_TEXT_MISSING = 'NPM_RELEASE_LICENSE_TEXT_MISSING'
PYYAML_LICENSE_MISSING = 'NPM_RELEASE_PYYAML_LICENSE_MISSING'
LINK_INSIDE = 'NPM_RELEASE_LINK_INSIDE'
MANIFEST_MISSING = 'NPM_RELEASE_MANIFEST_MISSING'
MANIFEST_UNREADABLE = 'NPM_RELEASE_MANIFEST_UNREADABLE'
MANIFEST_INVALID = 'NPM_RELEASE_MANIFEST_INVALID'
MANIFEST_FILE_MISSING = 'NPM_RELEASE_MANIFEST_FILE_MISSING'
MANIFEST_FILE_CHANGED = 'NPM_RELEASE_MANIFEST_FILE_CHANGED'
MANIFEST_FILE_UNLISTED = 'NPM_RELEASE_FILE_UNLISTED'
INSTALL_METADATA_MISSING = 'NPM_RELEASE_INSTALL_METADATA_MISSING'
INSTALL_METADATA_UNREADABLE = 'NPM_RELEASE_INSTALL_METADATA_UNREADABLE'
INSTALL_METADATA_NAME_MISMATCH = 'NPM_RELEASE_INSTALL_METADATA_NAME_MISMATCH'
INSTALL_METADATA_VERSION_MISMATCH = (
    'NPM_RELEASE_INSTALL_METADATA_VERSION_MISMATCH'
)
INSTALL_METADATA_DIGEST_MISMATCH = (
    'NPM_RELEASE_INSTALL_METADATA_DIGEST_MISMATCH'
)
FOLDER_UNREADABLE = 'NPM_RELEASE_FOLDER_UNREADABLE'
NO_FINDINGS = 'NPM_RELEASE_NO_FINDINGS'

_VERSION_RE = re.compile(
    r'[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?\Z'
)
_PYYAML_LICENSE_PATH = 'python/_vendor/yaml/LICENSE'
_LICENCE_NAME_RE = re.compile(
    r'(?:LICEN[CS]E|COPYING)(?:[-.].*)?\Z', re.IGNORECASE
)


def _add(findings, code):
    if code not in findings:
        findings.append(code)


def _read_at(root_descriptor, relative):
    """Return ``(bytes, None)`` or ``(None, reason)`` using the shared reader."""
    return artifact_manifest._read_at(root_descriptor, relative)


def _is_missing(reason):
    return reason == artifact_manifest._READ_MISSING


def _scan_tree(root_value):
    """Return ``(link paths, regular file paths)`` without following links."""
    links = set()
    files = set()

    def _raise(error):
        raise error

    try:
        walker = os.walk(
            root_value, followlinks=False, onerror=_raise
        )
        for directory, directory_names, file_names in walker:
            base = os.path.relpath(directory, root_value)
            prefix = '' if base == '.' else base.replace(os.sep, '/') + '/'
            for name in list(directory_names):
                full_path = os.path.join(directory, name)
                if os.path.islink(full_path):
                    links.add(prefix + name)
                    directory_names.remove(name)
            for name in file_names:
                full_path = os.path.join(directory, name)
                relative = prefix + name
                if os.path.islink(full_path):
                    links.add(relative)
                    continue
                try:
                    info = os.lstat(full_path)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    files.add(relative)
    except OSError:
        return links, files
    return links, files


def _has_top_level_license(root_descriptor):
    """Return True for a non-empty licence text file at the folder top."""
    try:
        names = os.listdir(root_descriptor)
    except OSError:
        return False
    for name in names:
        if _LICENCE_NAME_RE.fullmatch(name) is None:
            continue
        data, reason = _read_at(root_descriptor, name)
        if reason is None and data.strip():
            return True
    return False


def _read_package_json(root_descriptor, findings):
    data, reason = _read_at(root_descriptor, 'package.json')
    if reason is not None:
        if _is_missing(reason):
            _add(findings, PACKAGE_JSON_MISSING)
        else:
            _add(findings, PACKAGE_JSON_UNREADABLE)
        return None
    try:
        parsed = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        _add(findings, PACKAGE_JSON_UNREADABLE)
        return None
    if type(parsed) is not dict:
        _add(findings, PACKAGE_JSON_UNREADABLE)
        return None
    return parsed


def _check_package_fields(package_data, findings):
    name = package_data.get('name')
    if type(name) is not str:
        _add(findings, NAME_INVALID)
    else:
        if 'placeholder' in name.lower():
            _add(findings, NAME_PLACEHOLDER)
        try:
            npm_package_name.validate_package_name(name)
        except npm_package_name.ValidationError:
            _add(findings, NAME_INVALID)

    version = package_data.get('version')
    if type(version) is not str:
        _add(findings, VERSION_INVALID)
    else:
        if 'placeholder' in version.lower():
            _add(findings, VERSION_PLACEHOLDER)
        if _VERSION_RE.fullmatch(version) is None:
            _add(findings, VERSION_INVALID)

    if package_data.get('private') is True:
        _add(findings, PRIVATE_TRUE)

    license_value = package_data.get('license')
    if type(license_value) is not str or not license_value.strip():
        _add(findings, LICENSE_MISSING)


def _check_manifest(root_descriptor, scanned_files, findings):
    manifest_bytes, reason = _read_at(
        root_descriptor, pack_manifest.MANIFEST_NAME
    )
    if reason is not None:
        if _is_missing(reason):
            _add(findings, MANIFEST_MISSING)
        else:
            _add(findings, MANIFEST_UNREADABLE)
        return None, None

    artifact_digest = None
    digests = artifact_manifest.manifest_digests(manifest_bytes)
    if type(digests) is tuple:
        artifact_digest = digests[0]

    parsed = artifact_manifest._parse_manifest(manifest_bytes)
    if type(parsed) is not list:
        _add(findings, MANIFEST_INVALID)
        return manifest_bytes, artifact_digest

    listed = set()
    for relative, expected_digest, expected_size in parsed:
        listed.add(relative)
        data, read_reason = _read_at(root_descriptor, relative)
        if read_reason is not None:
            if _is_missing(read_reason):
                _add(findings, MANIFEST_FILE_MISSING)
            else:
                _add(findings, MANIFEST_FILE_CHANGED)
            continue
        if (len(data) != expected_size
                or hashlib.sha256(data).hexdigest() != expected_digest):
            _add(findings, MANIFEST_FILE_CHANGED)

    exempt = {pack_manifest.MANIFEST_NAME,
              pack_manifest.METADATA_RELATIVE_PATH}
    for relative in sorted(scanned_files):
        if relative in exempt:
            continue
        if relative not in listed:
            _add(findings, MANIFEST_FILE_UNLISTED)
    return manifest_bytes, artifact_digest


def _check_install_metadata(root_descriptor, package_data, artifact_digest,
                            findings):
    data, reason = _read_at(
        root_descriptor, pack_manifest.METADATA_RELATIVE_PATH
    )
    if reason is not None:
        if _is_missing(reason):
            _add(findings, INSTALL_METADATA_MISSING)
        else:
            _add(findings, INSTALL_METADATA_UNREADABLE)
        return
    try:
        metadata = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        _add(findings, INSTALL_METADATA_UNREADABLE)
        return
    if type(metadata) is not dict:
        _add(findings, INSTALL_METADATA_UNREADABLE)
        return

    if package_data is not None:
        if metadata.get('package_name') != package_data.get('name'):
            _add(findings, INSTALL_METADATA_NAME_MISMATCH)
        if metadata.get('package_version') != package_data.get('version'):
            _add(findings, INSTALL_METADATA_VERSION_MISMATCH)
    if (artifact_digest is not None
            and metadata.get('artifact_digest') != artifact_digest):
        _add(findings, INSTALL_METADATA_DIGEST_MISMATCH)


def preflight(folder):
    """Return the ordered list of fixed finding codes for ``folder``."""
    findings = []
    try:
        root_value = os.fspath(folder)
    except TypeError:
        return [FOLDER_UNREADABLE]
    if type(root_value) is not str or not root_value:
        return [FOLDER_UNREADABLE]
    try:
        root_info = os.lstat(root_value)
    except OSError:
        return [FOLDER_UNREADABLE]
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        return [FOLDER_UNREADABLE]

    root_descriptor, _root_reason = artifact_manifest._open_root_directory(
        root_value
    )
    if root_descriptor is None:
        return [FOLDER_UNREADABLE]
    try:
        links, scanned_files = _scan_tree(root_value)
        if links:
            _add(findings, LINK_INSIDE)

        package_data = _read_package_json(root_descriptor, findings)
        if package_data is not None:
            _check_package_fields(package_data, findings)

        if not _has_top_level_license(root_descriptor):
            _add(findings, LICENSE_TEXT_MISSING)
        yaml_data, yaml_reason = _read_at(
            root_descriptor, _PYYAML_LICENSE_PATH
        )
        if yaml_reason is not None or not yaml_data.strip():
            _add(findings, PYYAML_LICENSE_MISSING)

        _manifest_bytes, artifact_digest = _check_manifest(
            root_descriptor, scanned_files, findings
        )
        _check_install_metadata(
            root_descriptor, package_data, artifact_digest, findings
        )
    finally:
        os.close(root_descriptor)
    return findings


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Run read-only release preflight on one package folder.'
    )
    parser.add_argument('folder', help='Path to a finished package folder')
    args = parser.parse_args(argv)

    findings = preflight(args.folder)
    if not findings:
        print(NO_FINDINGS)
        return 0
    for code in findings:
        print(code)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
