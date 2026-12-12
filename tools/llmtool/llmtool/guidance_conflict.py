"""Resolve only a generated guidance digest conflict in a private Git index.

The merge takes main's exact config. Its immediate child is the ordinary
publish refresh. This keeps main's paths inherited and the generated file
out of Developer attribution, even when both branches edited one document.
"""

import tempfile

from . import guidance_refresh, task_completion as tc
from .guidance_refresh import CONFIG_REL_PATH
from .task_completion_part3 import _private_git_repository


def _oid(raw):
    value = raw.decode('ascii').strip()
    if not tc._HEX40.fullmatch(value):
        tc._stop('GIT_INSPECTION_FAILED')
    return value


def _blob(run, tree, path):
    entry = run(('ls-tree', tree, '--', path), limit=4096)
    if not entry.startswith(b'100644 blob '):
        tc._stop('GIT_INSPECTION_FAILED')
    return run(('cat-file', 'blob', f'{tree}:{path}'), limit=1024 * 1024)


def _config(run, tree):
    raw = _blob(run, tree, CONFIG_REL_PATH)
    blobs = {p: _blob(run, tree, p) for p in guidance_refresh.GUIDANCE_FILES}
    config = guidance_refresh._load_config_bytes(raw)
    if guidance_refresh.refreshed_bytes(raw, blobs) != raw:
        tc._stop('GIT_INSPECTION_FAILED')
    return raw, config['codex_only']


def _replace_digest(run, oid):
    run(('update-index', '--add', '--cacheinfo', '100644', oid, CONFIG_REL_PATH))
    return _oid(run(('write-tree',)))


def _prepare(run, head, main):
    raw, status = run(('merge-tree', '--write-tree', '--name-only', '--no-messages',
                       '-z', head, main), allow_exit_1=True, return_exit_code=True,
                      limit=1024 * 1024)
    fields = raw.split(b'\0')
    if status != 1 or fields[1:] != [CONFIG_REL_PATH.encode(), b'']:
        return None
    tree = _oid(fields[0])
    main_raw, exceptions = _config(run, main)
    if _config(run, head)[1] != exceptions:
        return None
    blobs = {p: _blob(run, tree, p) for p in guidance_refresh.GUIDANCE_FILES}
    fresh = guidance_refresh.refreshed_bytes(main_raw, blobs)
    if fresh == main_raw:
        return None
    main_blob = _oid(run(('rev-parse', '--verify', f'{main}:{CONFIG_REL_PATH}')))
    run(('read-tree', tree))
    return _replace_digest(run, main_blob), fresh


def is_merge(root, commit, first, main):
    """Reconstruct the entire intermediate tree without trusting a message."""
    try:
        with _private_git_repository(root) as run:
            prepared = _prepare(run, first, main)
            return (prepared is not None and
                    _oid(run(('rev-parse', '--verify', commit + '^{tree}'))) == prepared[0])
    except Exception:
        return False


def can_resolve(root, head, main):
    with _private_git_repository(root) as run:
        return _prepare(run, head, main) is not None


def build(root, head, main):
    """Add only objects. Never check out a conflict or publish the intermediate."""
    with _private_git_repository(root, persist_objects=True) as run:
        prepared = _prepare(run, head, main)
        if prepared is None:
            tc._stop('MERGE_PR_CONFLICT')
        tree, fresh = prepared
        merge = _oid(run(('commit-tree', tree, '-p', head, '-p', main,
                          '-m', 'Merge main with its guidance digest')))
        with tempfile.NamedTemporaryFile() as config:
            config.write(fresh)
            config.flush()
            blob = _oid(run(('hash-object', '-w', '--no-filters', config.name)))
        final = _replace_digest(run, blob)
        candidate = _oid(run(('commit-tree', final, '-p', merge,
                              '-m', 'Refresh guidance-drift.json hash')))
    if tc._developer_tip(root, head, candidate, main) != head:
        tc._stop('GIT_INSPECTION_FAILED')
    return candidate
