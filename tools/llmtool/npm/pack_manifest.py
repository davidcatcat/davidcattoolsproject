"""Write the canonical packed-file manifest into a built npm tree.

The tree builder writes only the packed files. This module adds the manifest
step: it lists every file under the tree except the manifest itself and the
install metadata, builds the canonical bytes through
:mod:`llmtool.artifact_manifest`, writes those bytes under ``MANIFEST_NAME``
and reports the artifact digest (the SHA-256 of the manifest bytes as
written). It also writes ``install-metadata.json`` in the parent directory of
the packed ``python/llmtool`` package, carrying the installed-mode metadata
that :func:`llmtool.install_mode.decide_install_mode` accepts.

A refusal returns one of the existing ``ARTIFACT_MANIFEST_*`` codes and writes
nothing. A link, a file outside the tree, a missing or unreadable
``package.json``, a refused package name or version, or a name the manifest
module refuses is therefore refused before any write.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys

_LLMTOOL_ROOT = Path(__file__).resolve().parents[1]
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import artifact_manifest, install_mode  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402

MANIFEST_NAME = 'artifact-manifest.json'
METADATA_NAME = 'install-metadata.json'
METADATA_RELATIVE_PATH = 'python/' + METADATA_NAME


def _raise_walk_error(error):
    raise error


def _collect_relative_paths(root_value):
    """Return the tree's relative POSIX file paths, or a refusal code.

    The manifest's own path and the install metadata path are skipped so a
    second run sees the same tree. Any link is refused with the manifest
    module's not-regular code, and an unreadable directory refuses with its
    unreadable code.
    """
    relative_paths = []
    try:
        for directory, directory_names, file_names in os.walk(
                root_value, followlinks=False, onerror=_raise_walk_error):
            for name in directory_names:
                if os.path.islink(os.path.join(directory, name)):
                    return artifact_manifest.ARTIFACT_MANIFEST_NOT_REGULAR
            for name in file_names:
                full_path = os.path.join(directory, name)
                if os.path.islink(full_path):
                    return artifact_manifest.ARTIFACT_MANIFEST_NOT_REGULAR
                relative = os.path.relpath(
                    full_path, root_value
                ).replace(os.sep, '/')
                if relative in (MANIFEST_NAME, METADATA_RELATIVE_PATH):
                    continue
                relative_paths.append(relative)
    except OSError:
        return artifact_manifest.ARTIFACT_MANIFEST_UNREADABLE
    return relative_paths


def _build_metadata_bytes(root_value, artifact_digest):
    """Return the install metadata bytes, or a refusal code."""
    package_path = os.path.join(root_value, 'package.json')
    try:
        info = os.lstat(package_path)
    except FileNotFoundError:
        return artifact_manifest.ARTIFACT_MANIFEST_UNREADABLE
    except OSError:
        return artifact_manifest.ARTIFACT_MANIFEST_UNREADABLE
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return artifact_manifest.ARTIFACT_MANIFEST_NOT_REGULAR
    try:
        with open(package_path, 'rb') as handle:
            raw_package = handle.read()
    except OSError:
        return artifact_manifest.ARTIFACT_MANIFEST_UNREADABLE
    try:
        package_data = json.loads(raw_package.decode('utf-8'))
    except (UnicodeError, ValueError):
        return artifact_manifest.ARTIFACT_MANIFEST_INVALID
    if type(package_data) is not dict:
        return artifact_manifest.ARTIFACT_MANIFEST_INVALID
    metadata = {
        'schema_version': 1,
        'mode': install_mode.InstallMode.INSTALLED.value,
        'package_name': package_data.get('name'),
        'package_version': package_data.get('version'),
        'artifact_digest': artifact_digest,
    }
    try:
        install_mode.decide_install_mode(metadata, has_git_dir=None)
    except LLMToolError:
        return artifact_manifest.ARTIFACT_MANIFEST_INVALID
    return json.dumps(
        metadata, sort_keys=True, separators=(',', ':'), ensure_ascii=False
    ).encode('utf-8')


def write_manifest(tree):
    """Write the manifest and install metadata under ``tree`` and return its digest.

    Returns the 64 lowercase hexadecimal SHA-256 of the manifest bytes written,
    or one of the ``ARTIFACT_MANIFEST_*`` refusal codes. On a refusal the tree
    is left untouched. The manifest lists neither itself nor the install
    metadata.
    """
    try:
        root_value = os.fspath(tree)
    except TypeError:
        return artifact_manifest.ARTIFACT_MANIFEST_INVALID
    if type(root_value) is not str or not root_value:
        return artifact_manifest.ARTIFACT_MANIFEST_INVALID

    try:
        root_info = os.lstat(root_value)
    except OSError:
        return artifact_manifest.ARTIFACT_MANIFEST_UNREADABLE
    if stat.S_ISLNK(root_info.st_mode):
        return artifact_manifest.ARTIFACT_MANIFEST_NOT_REGULAR
    if not stat.S_ISDIR(root_info.st_mode):
        return artifact_manifest.ARTIFACT_MANIFEST_UNREADABLE

    relative_paths = _collect_relative_paths(root_value)
    if type(relative_paths) is not list:
        return relative_paths

    manifest_bytes = artifact_manifest.build_manifest(
        root_value, relative_paths
    )
    if type(manifest_bytes) is not bytes:
        return manifest_bytes

    digests = artifact_manifest.manifest_digests(manifest_bytes)
    if type(digests) is not tuple:
        return digests
    artifact_digest, _integrity = digests

    metadata_bytes = _build_metadata_bytes(root_value, artifact_digest)
    if type(metadata_bytes) is not bytes:
        return metadata_bytes

    manifest_path = os.path.join(root_value, MANIFEST_NAME)
    try:
        info = os.lstat(manifest_path)
    except FileNotFoundError:
        info = None
    except OSError:
        return artifact_manifest.ARTIFACT_MANIFEST_UNREADABLE
    if info is not None:
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            return artifact_manifest.ARTIFACT_MANIFEST_NOT_REGULAR

    metadata_dir = os.path.join(root_value, 'python')
    try:
        dir_info = os.lstat(metadata_dir)
    except OSError:
        return artifact_manifest.ARTIFACT_MANIFEST_UNREADABLE
    if stat.S_ISLNK(dir_info.st_mode) or not stat.S_ISDIR(dir_info.st_mode):
        return artifact_manifest.ARTIFACT_MANIFEST_NOT_REGULAR

    metadata_path = os.path.join(metadata_dir, METADATA_NAME)
    try:
        metadata_info = os.lstat(metadata_path)
    except FileNotFoundError:
        metadata_info = None
    except OSError:
        return artifact_manifest.ARTIFACT_MANIFEST_UNREADABLE
    if metadata_info is not None:
        if stat.S_ISLNK(metadata_info.st_mode) or not stat.S_ISREG(metadata_info.st_mode):
            return artifact_manifest.ARTIFACT_MANIFEST_NOT_REGULAR

    try:
        with open(manifest_path, 'wb') as handle:
            handle.write(manifest_bytes)
        with open(metadata_path, 'wb') as handle:
            handle.write(metadata_bytes)
    except OSError:
        return artifact_manifest.ARTIFACT_MANIFEST_UNREADABLE
    return artifact_digest


def main(argv=None):
    """CLI wrapper: write the manifest for one tree and print its digest."""
    parser = argparse.ArgumentParser(
        description='Write the canonical artifact manifest into a built tree.'
    )
    parser.add_argument('tree', help='Path to the built npm tree')
    args = parser.parse_args(argv)

    result = write_manifest(args.tree)
    if result.startswith('ARTIFACT_MANIFEST_'):
        print(result, file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
