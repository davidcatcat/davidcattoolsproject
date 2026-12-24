"""Write the public source of one exact commit into an empty folder.

The product files are the ones ``build_tree.py`` selects from that commit;
this module holds no second list of them. Added are the files of this npm
folder that the release build uses. Each file is written at the place it has
in the repository, so the package tree can be built again from the export. The
licence text and the README of the npm folder are written a second time at the
top of the export, where a reader of the public repository looks for them.

Only stored files of the commit are exported, never the working folder. The
helper files that choose the files and make the digest must be the ones stored
in that commit, or the export is refused. Every file is read before the first
write. The helper writes no ``.git``, uses no network and starts no program
but git for reading. It publishes nothing, and its result is no permission to
publish.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

_NPM_DIR = Path(__file__).resolve().parent
if str(_NPM_DIR) not in sys.path:
    sys.path.insert(0, str(_NPM_DIR))
_LLMTOOL_ROOT = _NPM_DIR.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import artifact_manifest  # noqa: E402
import build_tree  # noqa: E402

# Files of the npm folder that the release build uses. They are not product
# files, so build_tree.py does not select them.
NPM_BUILD_FILES = (
    'npm/LICENSE',
    'npm/README.md',
    'npm/bin/llmtool.js',
    'npm/build_tree.py',
    'npm/pack_manifest.py',
    'npm/package.json',
    'npm/python_bootstrap.py',
    'npm/release_preflight.py',
    'npm/vendor_yaml.py',
)
# Files of the list above that are also written at the top of the export, by
# the name they get there.
TOP_LEVEL_COPIES = {
    'LICENSE': 'npm/LICENSE',
    'README.md': 'npm/README.md',
}


def _repository_path(prefix, source_rel):
    """Return the repository path of one path as build_tree.py names it."""
    treeguard_token = build_tree._TREEGUARD_PACKAGE_DIR + '/'
    if source_rel.startswith(treeguard_token):
        base = build_tree._treeguard_commit_base(prefix)
        return f'{base}/{source_rel[len(treeguard_token):]}'
    if source_rel.startswith(build_tree._DOCS_GUIDES_DIR + '/'):
        return source_rel
    return f'{prefix}/{source_rel}' if prefix else source_rel


def _commit_entries(repo_root, commit):
    proc = build_tree._run_git(
        repo_root, ['ls-tree', '-r', '-z', '--full-tree', commit]
    )
    if proc.returncode != 0:
        raise build_tree.CommitBuildError('cannot read the commit tree')
    return build_tree._parse_git_tree(proc.stdout)


def _require_running_files(repo_root, prefix, entries):
    """Refuse unless the running helper files are the ones in the commit.

    They choose the exported files and make the digest, so another version of
    them could give a result that the commit alone does not explain.
    """
    running = (
        ('npm/export_source.py', __file__),
        ('npm/build_tree.py', build_tree.__file__),
        ('llmtool/artifact_manifest.py', artifact_manifest.__file__),
    )
    advice = 'run the helper from a clean checkout of that commit'
    for source_rel, running_file in running:
        path = _repository_path(prefix, source_rel)
        mode, kind, oid = entries.get(path, (None, None, None))
        if kind != 'blob' or mode not in build_tree._REGULAR_MODES:
            raise build_tree.CommitBuildError(
                f'the commit holds no regular file {path}; {advice}'
            )
        try:
            running_bytes = Path(running_file).read_bytes()
        except OSError as exc:
            raise build_tree.CommitBuildError(
                f'cannot read the running copy of {path}; {advice}'
            ) from exc
        if running_bytes != build_tree._read_commit_blobs(repo_root, [oid])[oid]:
            raise build_tree.CommitBuildError(
                f'the running copy of {path} differs from the commit; {advice}'
            )


def _select_files(repo_root, source_resolved, commit):
    """Return ``{export path: object id}`` for the public source."""
    commit = build_tree._require_exact_commit(repo_root, commit)
    prefix = build_tree._commit_source_prefix(repo_root, source_resolved)
    entries = _commit_entries(repo_root, commit)
    _require_running_files(repo_root, prefix, entries)
    product = dict(
        build_tree._collect_commit_files(repo_root, source_resolved, commit)
    )
    for required in build_tree._REQUIRED_FILES:
        if required not in product:
            raise build_tree.BuildTreeError(
                f'required source file missing: {required}'
            )

    selected = {}
    for source_rel, oid in product.items():
        path = _repository_path(prefix, source_rel)
        # Fail closed if build_tree.py ever maps a path in a way not known here.
        if path not in entries or entries[path][2] != oid:
            raise build_tree.CommitBuildError(
                f'cannot find the repository place of: {source_rel}'
            )
        selected[path] = oid
    for source_rel in NPM_BUILD_FILES:
        path = _repository_path(prefix, source_rel)
        if path not in entries:
            raise build_tree.BuildTreeError(
                f'required source file missing: {source_rel}'
            )
        mode, kind, oid = entries[path]
        if kind != 'blob' or mode not in build_tree._REGULAR_MODES:
            raise build_tree.CommitBuildError(
                f'non-regular entry in commit: {source_rel}'
            )
        selected[path] = oid
    for top_name, source_rel in TOP_LEVEL_COPIES.items():
        selected[top_name] = selected[_repository_path(prefix, source_rel)]
    return selected


def export_source(source_dir, commit, output_dir):
    """Write the public source of ``commit`` under ``output_dir``.

    Returns ``(paths, digest)``: the sorted export paths written and the
    SHA-256 of the canonical manifest of their paths, sizes and file digests.
    A refusal raises ``build_tree.BuildTreeError`` before anything is written.
    """
    source_resolved = Path(source_dir).resolve()
    output_path = Path(output_dir)
    repo_root = build_tree._find_repo_root(source_resolved)
    if repo_root is None:
        raise build_tree.CommitBuildError(
            'source directory is not inside a git repository'
        )
    build_tree._validate_output_dir(output_path, source_resolved)

    selected = _select_files(repo_root, source_resolved, commit)
    paths = artifact_manifest._validated_paths(sorted(selected))
    if type(paths) is not list:
        raise build_tree.CommitBuildError(f'unsafe path in commit: {paths}')
    blobs = build_tree._read_commit_blobs(repo_root, selected.values())

    output_path.mkdir(mode=build_tree._DIR_MODE, parents=True, exist_ok=True)
    for path in paths:
        target = output_path / path
        target.parent.mkdir(
            mode=build_tree._DIR_MODE, parents=True, exist_ok=True
        )
        # 'x' stops two names that are one file on a case-blind file system.
        with open(target, 'xb') as handle:
            handle.write(blobs[selected[path]])
        os.chmod(target, build_tree._FILE_MODE)

    manifest = artifact_manifest.build_manifest(output_path, paths)
    digests = artifact_manifest.manifest_digests(manifest)
    if type(digests) is not tuple:
        code = manifest if type(manifest) is str else digests
        raise build_tree.BuildTreeError(f'cannot digest the export: {code}')
    return paths, digests[0]


def main(argv=None):
    """CLI wrapper: export one commit, print the paths and then the digest."""
    parser = argparse.ArgumentParser(
        description='Write the public source of one exact commit into an '
                    'empty folder. Publishes nothing and is no permission '
                    'to publish.'
    )
    parser.add_argument(
        'source_dir', help='Path to the repository tools/llmtool directory'
    )
    parser.add_argument('commit', help='Exact full commit id to export')
    parser.add_argument(
        'output_dir', help='Empty or absent output directory outside the repo'
    )
    args = parser.parse_args(argv)

    try:
        paths, digest = export_source(
            args.source_dir, args.commit, args.output_dir
        )
    except (build_tree.BuildTreeError, OSError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1

    for path in paths:
        print(path)
    print(digest)
    return 0


if __name__ == '__main__':
    # In a partial clone git would otherwise fetch missing files by network.
    os.environ['GIT_NO_LAZY_FETCH'] = '1'
    raise SystemExit(main())
