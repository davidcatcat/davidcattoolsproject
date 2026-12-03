"""Merge-time renamed-import check (#3210).

A head that is behind main can merge cleanly in Git and still break the tool: the
head imports a name that main renamed or removed (the #3199/#3192 outage class).
``check`` reads the Python sources of the PR head merged onto the main commit the
merge gate judged and refuses when ``import_name_check`` finds such a name.

``task_advance._merge_once`` calls it only after the main gate admitted a head
with ``behind_by`` of at least 1, and before any label, claim or merge. An ahead
or identical head never reaches this module and runs no Git command for it.
Plan mode runs the same check; the one fetch of main into the Task D6 writes no
Task state.

The check uses exactly the main SHA the gate read from GitHub, never a second
main read. When that commit is not in the D6, ``origin main`` is fetched into the
D6 once; a commit that is still missing, or a fetched main that is a different
commit, is refused.

Every refusal is a ``MERGE_REFUSED`` outcome with a named code. The findings name
the importing path, module and name only and carry no source text. Unparsable
files are not a refusal: ``import_name_check`` already leaves them out of the
findings.
"""

from __future__ import annotations

from . import import_name_check, merge_tree_sources, task_completion

IMPORT_NAME_REFUSED = 'MERGE_IMPORT_NAME_REFUSED'
MAIN_UNAVAILABLE = 'MERGE_IMPORT_MAIN_UNAVAILABLE'
MAIN_CHANGED = 'MERGE_IMPORT_MAIN_CHANGED'
SOURCES_REFUSED = 'MERGE_IMPORT_SOURCES_REFUSED'
CONFLICT = 'MERGE_IMPORT_CONFLICT'
CHECK_FAILED = 'MERGE_IMPORT_CHECK_FAILED'
REFUSAL_CODES = frozenset({IMPORT_NAME_REFUSED, MAIN_UNAVAILABLE, MAIN_CHANGED,
                           SOURCES_REFUSED, CONFLICT, CHECK_FAILED})


def _refusal(codes, result=None):
    return {'step': 'MERGE_REFUSED', 'codes': list(codes), 'result': result}


def _hex40(value):
    return type(value) is str and task_completion._HEX40.fullmatch(value) is not None


def _output(result):
    """Return the stripped text of a finished Git command, or None when it failed."""
    if getattr(result, 'returncode', 1) != 0:
        return None
    out = getattr(result, 'stdout', None)
    if type(out) is bytes:
        try:
            out = out.decode('utf-8', 'strict')
        except UnicodeError:
            return None
    return out.strip() if type(out) is str else None


def _run(git_runner, root, args):
    try:
        return _output(git_runner(root, args))
    except Exception:
        return None


def _has_commit(git_runner, root, sha):
    return _run(git_runner, root, ['cat-file', '-e', f'{sha}^{{commit}}']) is not None


_FETCH_NO_AUTO_GC_OPTS = ('-c', 'gc.auto=0', '-c', 'maintenance.auto=0')


def _main_refusal(git_runner, root, main_sha):
    """Return a refusal when main_sha cannot be used in the D6, else None.

    Fetches origin main into the D6 at most once, and only when main_sha is
    missing. After a fetch the fetched main must be exactly main_sha.
    """
    if _has_commit(git_runner, root, main_sha):
        return None
    if _run(git_runner, root, [*_FETCH_NO_AUTO_GC_OPTS, 'fetch', 'origin', 'main']) is None:
        return _refusal([MAIN_UNAVAILABLE])
    fetched = _run(git_runner, root, ['rev-parse', '--verify', 'FETCH_HEAD^{commit}'])
    if not _hex40(fetched) or not _has_commit(git_runner, root, main_sha):
        return _refusal([MAIN_UNAVAILABLE])
    if fetched != main_sha:
        return _refusal([MAIN_CHANGED])
    return None


def check(root, main_sha, head_sha, *, git_runner):
    """Return None when head_sha merged onto main_sha imports no missing name.

    Otherwise return a ``MERGE_REFUSED`` outcome dict. git_runner is called as
    ``git_runner(root, args)`` and returns a finished process (returncode and
    stdout); it is used for the main-presence check and the one fetch.
    """
    if not _hex40(main_sha):
        return _refusal([MAIN_UNAVAILABLE])
    refusal = _main_refusal(git_runner, root, main_sha)
    if refusal is not None:
        return refusal
    try:
        merged = merge_tree_sources.read_merged_python_sources(root, main_sha, head_sha)
    except Exception as error:
        code = getattr(error, 'completion_code', None)
        if code not in merge_tree_sources.REFUSAL_CODES:
            code = merge_tree_sources.GIT_FAILED
        return _refusal([SOURCES_REFUSED, code], {'sources_code': code})
    if isinstance(merged, merge_tree_sources.MergeConflict):
        # GitHub reported the PR mergeable, so a conflict here is not expected.
        return _refusal([CONFLICT], {'conflict_paths': list(merged.paths)})
    if not isinstance(merged, merge_tree_sources.MergedSources):
        return _refusal([CHECK_FAILED])
    try:
        report = import_name_check.renamed_name_references(dict(merged.sources))
        findings = [{'path': path, 'module': module, 'name': name}
                    for path, module, name in report['findings']]
    except Exception:
        return _refusal([CHECK_FAILED])
    if findings:
        return _refusal([IMPORT_NAME_REFUSED],
                        {'main': main_sha, 'head': head_sha, 'findings': findings})
    return None
