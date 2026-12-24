"""Publish-shaped Git runner for one project worktree (#2793 piece 3).

``task_advance._publish_task`` calls Git through a runner it is handed: a
callable ``runner(root, args)`` that gives back an object with ``returncode``,
``stdout`` and ``stderr``. ``project_publish_runner`` builds such a callable for
one project target and one commit identity. Its only caller is ``task_advance``
in project mode (piece 3b), which also reads the worktree's status through
``read_worktree_status``; a Task in own mode never reaches this module.

Every local command goes through the protected runner
(``project_git_runner.run_project_git``) and every remote branch head read,
fetch and push through the network leg (``project_git_network``); this module
starts Git no other way. An argument list is accepted only when it is one the
publish path on main uses (``_local_command``, ``_remote_command``); any other
list is refused before any process starts.

How the publish path's lists are fitted to the protected runner:

- ``--no-replace-objects`` before the subcommand is dropped: the protected
  runner always applies it. ``--literal-pathspecs`` is dropped too: the
  protected runner always takes paths literally (``_literal_paths``).
- ``merge-base --is-ancestor`` and ``cat-file -e`` answer by exit status.
- A branch head read, a fetch and a push that name the remote ``origin`` are
  the network leg's ``read_remote_head``, ``fetch_commit`` and
  ``push_commit`` with the registered address. A branch head read answers
  ``<commit>\\trefs/heads/<branch>\\n``, or nothing for a missing branch, as
  ``git ls-remote`` does. The push sends the exact commit ``HEAD`` names,
  read through the protected runner just before.
- A commit carries the identity the caller gave; there is no default.

Only the protected runner's own report that Git exited non-zero
(``PROJECT_GIT_FAILED`` with an exit status, from a local command) becomes an
exit status in the answer, with empty output. Every other refusal (a refused
setting, command, address or argument list, a network failure, a push refusal
with its cause and reason words) is raised as it is, so a caller cannot
mistake a refusal for an answer.

``merge_project_pull_request`` (#2793 piece 3 of the review-and-merge note,
section 4) merges one project pull request at an exact head;
``task_advance._advance_project_merge`` calls it when merging a project's pull
request. Like the pull request call of publish it runs ``gh`` through
``project_publish_gh``: repository-explicit API paths only, from a private
empty working directory.

``read_merged_pull_request`` and ``require_found_merge`` answer whether the
Task's pull request is already merged on GitHub. They only read: one ``GET``
through the same ``gh`` call, no merge, no publish and no comment. The same
answer tells whether the open pull request at the recorded commit conflicts
with its target branch.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import subprocess
import tempfile

from . import project_context
from . import project_git_network as _network
from . import project_git_runner as _runner
from . import project_policy_gate
from .project_git_runner import ProjectGitError

ARGUMENTS_REFUSED = 'PROJECT_PUBLISH_ARGUMENTS_REFUSED'
HEAD_UNREADABLE = 'PROJECT_PUBLISH_HEAD_UNREADABLE'

# Merge refusals (fixed codes; none is retried).
PERMISSION_DENIED = 'PROJECT_PERMISSION_DENIED'
TARGET_BRANCH_MISMATCH = 'PROJECT_TARGET_BRANCH_MISMATCH'
MERGE_PULL_REQUEST_REFUSED = 'PROJECT_MERGE_PULL_REQUEST_REFUSED'
MERGE_TRUST_CHANGED = 'PROJECT_MERGE_TRUST_CHANGED'
MERGE_HEAD_MOVED = 'PROJECT_MERGE_HEAD_MOVED'
MERGE_REFUSED = 'PROJECT_MERGE_REFUSED'
MERGE_UNCLEAR = 'PROJECT_MERGE_UNCLEAR'
# Refusals of the read that looks for a merge made on GitHub.
PULL_REQUEST_UNREADABLE = 'PROJECT_PULL_REQUEST_UNREADABLE'
PULL_REQUEST_CLOSED = 'PROJECT_PULL_REQUEST_CLOSED'
PULL_REQUEST_CONFLICT = 'PROJECT_PULL_REQUEST_CONFLICT'
FOUND_MERGE_HEAD_MISMATCH = 'PROJECT_FOUND_MERGE_HEAD_MISMATCH'
FOUND_MERGE_COMMIT_INVALID = 'PROJECT_FOUND_MERGE_COMMIT_INVALID'
# llmtool's own pull requests are merged with --squash (task_advance).
MERGE_METHOD = 'squash'
_PR_NUMBER_MAX = 9999999

_NO_REPLACE = ('--no-replace-objects',)
_LITERAL_NO_REPLACE = ('--literal-pathspecs', '--no-replace-objects')
# task_advance._PUBLISH_SCREEN_DIFF, written out: a change there refuses here.
SCREEN_DIFF = ('--no-renames', '--no-ext-diff', '--no-textconv', '--no-color',
               '--text', '--src-prefix=a/', '--dst-prefix=b/')
# Fixed lists of the publish path (no variable part).
_FIXED = {
    ('rev-parse', '--show-toplevel'),
    ('branch', '--show-current'),
    ('ls-files', '--others', '--ignored', '--exclude-standard', '-z'),
    ('ls-files', '--others', '--exclude-standard', '-z'),
    ('diff', '--no-renames', '--name-only', '-z', 'HEAD'),
    ('diff', '--cached', '--no-renames', '--name-only', '-z', 'HEAD'),
    ('rev-parse', '--verify', 'HEAD'),
}
_COMMIT = re.compile(r'[0-9a-f]{40}\Z')
_TASK_LINE = re.compile(r'llmtool Task [A-Za-z0-9._-]{1,200}\Z')
_TITLE_MAX = 200


def _stop(code):
    raise ProjectGitError(code) from None


def _commit(value):
    return type(value) is str and _COMMIT.fullmatch(value) is not None


def _revision(value):
    return value == 'HEAD' or _commit(value)


def _path(value):
    """A relative path as publish's write paths are: no pattern is judged here."""
    return (type(value) is str and bool(value) and not value.startswith('/') and
            '\\' not in value and '\0' not in value and
            all(part not in ('', '.', '..') for part in value.split('/')))


def _title(value):
    return (type(value) is str and 0 < len(value) <= _TITLE_MAX and
            '\0' not in value and value == value.strip())


@dataclass(frozen=True)
class ProjectTarget:
    """One registered project worktree; checked without starting a process."""

    root: str
    common_dir: str
    slug: str
    allowed_origins: tuple
    project_key: str
    branch: str

    def __post_init__(self):
        if not _runner._absolute_real(self.root) or not _runner._absolute_real(self.common_dir):
            _stop(_runner.INPUT_INVALID)
        try:
            project_context._validate_project_id(self.project_key)
        except project_context.ProjectContextError:
            _stop(_runner.INPUT_INVALID)
        if not _runner.valid_branch_name(self.branch) or self.branch == 'HEAD':
            _stop(_runner.INPUT_INVALID)
        if type(self.allowed_origins) is not tuple:
            _stop(_runner.INPUT_INVALID)
        _network.registered_address(self.slug, list(self.allowed_origins))


def _local_command(args):
    """Return (protected runner arguments, answers by exit status) or None."""
    for prefix in (_LITERAL_NO_REPLACE, _NO_REPLACE, ()):
        if args[:len(prefix)] == prefix:
            rest = args[len(prefix):]
            break
    shape = _local_shape(prefix, rest)
    return None if shape is None else (rest, shape)


def _local_shape(prefix, rest):
    """True for an exit-status question, False for another list, None if unknown."""
    size = len(rest)
    if prefix == ():
        if rest in _FIXED:
            return False
        if size == 4 and rest[:2] == ('merge-base', '--is-ancestor'):
            return True if _revision(rest[2]) and _revision(rest[3]) else None
        if (size == 3 and rest[:2] == ('cat-file', '-e') and
                rest[2].endswith('^{commit}') and _commit(rest[2][:-len('^{commit}')])):
            return True
        if size == 3 and rest[:2] == ('merge', '--ff-only') and _commit(rest[2]):
            return False
        if size > 2 and rest[:2] == ('add', '--') and all(map(_path, rest[2:])):
            return False
        if (size == 5 and rest[0] == 'commit' and rest[1] == rest[3] == '-m' and
                _title(rest[2]) and _TASK_LINE.fullmatch(rest[4])):
            return False
        return None
    if prefix == _NO_REPLACE:
        if size == 3 and rest[0] == 'merge-base' and _commit(rest[1]) and _commit(rest[2]):
            return False
        if (size == 6 and rest[:4] == ('diff', '--no-renames', '--name-only', '-z') and
                _commit(rest[4]) and _commit(rest[5])):
            return False
        if (size > 4 and rest[:4] == ('rev-list', '--parents', 'HEAD', '--not') and
                all(map(_commit, rest[4:]))):
            return False
        if (size == 5 and rest[:4] == ('ls-tree', '-r', '--name-only', '-z') and
                _commit(rest[4])):
            return False
        if size == 3 and rest[:2] == ('cat-file', 'blob'):
            commit, colon, path = rest[2].partition(':')
            return False if colon and _commit(commit) and _path(path) else None
        if (size == 6 + len(SCREEN_DIFF) and
                rest[:5] == ('diff-tree', '-r', '-p', '--root', '--no-commit-id') and
                rest[5:-1] == SCREEN_DIFF and _commit(rest[-1])):
            return False
        if (size == 3 + len(SCREEN_DIFF) and rest[0] == 'diff' and
                rest[1:-2] == SCREEN_DIFF and _commit(rest[-2]) and _commit(rest[-1])):
            return False
        return None
    head = 1 + len(SCREEN_DIFF)
    if (size > head + 3 and rest[0] == 'diff' and rest[1:head] == SCREEN_DIFF and
            _commit(rest[head]) and _commit(rest[head + 1]) and rest[head + 2] == '--' and
            all(map(_path, rest[head + 3:]))):
        return False
    return None


def _remote_command(target, args):
    """Return (network operation, its argument) for a publish remote list, or None."""
    if len(args) == 4 and args[:3] == ('ls-remote', '--heads', 'origin'):
        branch = args[3][len('refs/heads/'):] if args[3].startswith('refs/heads/') else None
        if branch in (target.branch, 'main'):
            return 'ls-remote', branch
    if (len(args) == 5 and args[:4] == ('fetch', '--no-auto-gc', '--no-tags', 'origin') and
            _commit(args[4])):
        return 'fetch', args[4]
    if args == ('push', 'origin', f'HEAD:refs/heads/{target.branch}'):
        return 'push', target.branch
    return None


@dataclass(frozen=True)
class WorktreeStatus:
    branch: str
    head: str
    clean: bool


_STATUS_LIST = ('status', '--porcelain=v1', '-z', '--untracked-files=all')


def read_worktree_status(target):
    """Return the target worktree's ``WorktreeStatus`` through the protected runner.

    Each of the three reads (current branch, ``HEAD``, porcelain status) is a
    ``run_project_git`` call, so the worktree's binding, tree files and
    settings are judged by that runner's check before each one, the status
    read included. Any refusal is raised as it is.
    """
    if type(target) is not ProjectTarget:
        _stop(_runner.INPUT_INVALID)

    def read(args):
        return _runner.run_project_git(
            target.root, target.common_dir, list(args),
            allowed_origins=list(target.allowed_origins)).stdout

    branch = read(('branch', '--show-current'))
    head = read(('rev-parse', '--verify', 'HEAD'))
    status = read(_STATUS_LIST)
    try:
        branch_text = branch.decode('utf-8', 'strict')
        head_text = head.decode('ascii', 'strict')
    except UnicodeError:
        _stop(HEAD_UNREADABLE)
    if (not branch_text.endswith('\n') or not head_text.endswith('\n') or
            not _commit(head_text[:-1]) or (status and not status.endswith(b'\0'))):
        _stop(HEAD_UNREADABLE)
    return WorktreeStatus(branch_text[:-1], head_text[:-1], status == b'')


def _answer(args, returncode=0, stdout=b''):
    return subprocess.CompletedProcess(list(args), returncode, stdout=stdout, stderr=b'')


def project_publish_gh(_root, args, *, payload=None):
    """Run a repository-explicit PR API call with the push's verified gh."""
    config, program = _network._signed_in()
    with tempfile.TemporaryDirectory(prefix='llmtool-project-gh-') as directory:
        cwd = os.path.realpath(directory)
        env = _runner._base_env()
        env.update(GH_CONFIG_DIR=config, GIT_CEILING_DIRECTORIES=os.path.dirname(cwd))
        stream = {'stdin': subprocess.DEVNULL} if payload is None else {'input': payload}
        return subprocess.run([program, *args], cwd=cwd, env=env, **stream,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=30, check=False)


@dataclass(frozen=True)
class ProjectMerge:
    """A merge GitHub reported done: the pull request, its head and the new commit."""

    number: int
    head: str
    commit: str


def _pr_number(value):
    return type(value) is int and 1 <= value <= _PR_NUMBER_MAX


def _gh_json(args):
    """One ``gh`` call; (exit status, parsed answer or None). A failed start is unclear."""
    try:
        result = project_publish_gh(None, args)
    except ProjectGitError:
        raise
    except Exception:
        _stop(MERGE_UNCLEAR)
    returncode = getattr(result, 'returncode', None)
    if type(returncode) is not int:
        _stop(MERGE_UNCLEAR)
    try:
        answer = json.loads(result.stdout)
    except (ValueError, TypeError):
        answer = None
    return returncode, answer


def _same_repository(ref, slug):
    repo = ref.get('repo') if type(ref) is dict else None
    return type(repo) is dict and repo.get('full_name') == slug


def merge_project_pull_request(target, *, number, task_number, repository, base,
                               target_branch, permissions, trust_digest,
                               decided_trust_digest, head):
    """Squash-merge the Task's own pull request at exactly ``head`` (called by ``task_advance._advance_project_merge``).

    ``target`` is the project's ``ProjectTarget`` (its ``slug`` the project's
    repository, its ``branch`` the pull request's head branch). ``number`` is
    the pull request to merge; ``task_number`` and ``repository`` are the
    pull request recorded for this Task. ``base`` is that pull request's
    recorded base and ``target_branch`` the registered target branch.
    ``trust_digest`` is the trust digest read now and ``decided_trust_digest``
    the one the caller's merge decision was made with; ``head`` the exact
    head of that decision.

    Before any GitHub call (and before the sign-in check) it refuses: a wrong
    pull request or repository (``PROJECT_MERGE_PULL_REQUEST_REFUSED``), a
    base other than the target branch (``PROJECT_TARGET_BRANCH_MISMATCH``),
    no merge permission (``PROJECT_PERMISSION_DENIED``) and a changed trust
    digest (``PROJECT_MERGE_TRUST_CHANGED``). It then reads the pull request
    and refuses one that is not open, not the target's branch in the same
    repository, on another base, or at another head
    (``PROJECT_MERGE_HEAD_MOVED``). The merge call carries ``sha=head``, so
    GitHub itself refuses a head that moved after the read. A merge GitHub
    refuses is ``PROJECT_MERGE_REFUSED``; any unclear answer
    ``PROJECT_MERGE_UNCLEAR``. Nothing is retried. No force, no admin
    override and no change to the branch or its protection is ever asked.
    """
    if type(target) is not ProjectTarget or not _commit(head):
        _stop(_runner.INPUT_INVALID)
    slug = target.slug
    if (not _pr_number(number) or number != task_number or type(repository) is not str or
            repository != slug):
        _stop(MERGE_PULL_REQUEST_REFUSED)
    try:
        project_policy_gate.require_target_branch(target_branch, base)
    except Exception:
        _stop(TARGET_BRANCH_MISMATCH)
    try:
        project_policy_gate.require_operation_permission(permissions, 'merge')
    except Exception:
        _stop(PERMISSION_DENIED)
    if (type(trust_digest) is not str or not trust_digest or
            type(decided_trust_digest) is not str or trust_digest != decided_trust_digest):
        _stop(MERGE_TRUST_CHANGED)

    path = f'repos/{slug}/pulls/{number}'
    status, pull = _gh_json(['api', path, '--method', 'GET'])
    if status != 0 or type(pull) is not dict or pull.get('number') != number:
        _stop(MERGE_UNCLEAR)
    pull_base, pull_head = pull.get('base'), pull.get('head')
    if type(pull_base) is not dict or type(pull_head) is not dict:
        _stop(MERGE_UNCLEAR)
    if (pull.get('state') != 'open' or pull.get('merged') is True or
            not _same_repository(pull_head, slug) or pull_head.get('ref') != target.branch):
        _stop(MERGE_PULL_REQUEST_REFUSED)
    if not _same_repository(pull_base, slug) or pull_base.get('ref') != target_branch:
        _stop(TARGET_BRANCH_MISMATCH)
    if pull_head.get('sha') != head:
        _stop(MERGE_HEAD_MOVED)

    status, merged = _gh_json(['api', f'{path}/merge', '--method', 'PUT',
                               '-f', f'merge_method={MERGE_METHOD}', '-f', f'sha={head}'])
    if status != 0:
        _stop(MERGE_REFUSED)
    if type(merged) is not dict or merged.get('merged') is not True or not _commit(
            merged.get('sha')):
        _stop(MERGE_UNCLEAR)
    return ProjectMerge(number, head, merged['sha'])


def require_open_pull_request(target, *, number, repository, target_branch, head):
    """Read the open pull request and refuse unless it is still the recorded one.

    Only a GET is made; nothing on GitHub changes.  A pull request that is not
    open, or whose head or base is not from the target's branch and repository,
    is ``PROJECT_MERGE_PULL_REQUEST_REFUSED``; another base branch is
    ``PROJECT_TARGET_BRANCH_MISMATCH``; another head is
    ``PROJECT_MERGE_HEAD_MOVED``; an unreadable answer is
    ``PROJECT_MERGE_UNCLEAR``.
    """
    if type(target) is not ProjectTarget or not _commit(head):
        _stop(_runner.INPUT_INVALID)
    slug = target.slug
    if not _pr_number(number) or type(repository) is not str or repository != slug:
        _stop(MERGE_PULL_REQUEST_REFUSED)
    if type(target_branch) is not str or not target_branch:
        _stop(TARGET_BRANCH_MISMATCH)
    path = f'repos/{slug}/pulls/{number}'
    status, pull = _gh_json(['api', path, '--method', 'GET'])
    if status != 0 or type(pull) is not dict or pull.get('number') != number:
        _stop(MERGE_UNCLEAR)
    pull_base, pull_head = pull.get('base'), pull.get('head')
    if type(pull_base) is not dict or type(pull_head) is not dict:
        _stop(MERGE_UNCLEAR)
    if (pull.get('state') != 'open' or pull.get('merged') is True or
            not _same_repository(pull_head, slug) or pull_head.get('ref') != target.branch):
        _stop(MERGE_PULL_REQUEST_REFUSED)
    if not _same_repository(pull_base, slug) or pull_base.get('ref') != target_branch:
        _stop(TARGET_BRANCH_MISMATCH)
    if pull_head.get('sha') != head:
        _stop(MERGE_HEAD_MOVED)


read_open_pull_request = require_open_pull_request


def read_merged_pull_request(slug, number, *, head=None):
    """Read one pull request; None while it is open, GitHub's answer once merged.

    A pull request closed without a merge is ``PROJECT_PULL_REQUEST_CLOSED``.
    A read that failed, or an answer that is incomplete or contradicts itself,
    is ``PROJECT_PULL_REQUEST_UNREADABLE``. A refused sign-in check keeps its
    own code. Nothing about the merge is judged here: see
    ``require_found_merge``.

    With ``head``, the recorded commit, a pull request that is open at exactly
    that commit and that GitHub calls ``dirty`` is
    ``PROJECT_PULL_REQUEST_CONFLICT``. Any other ``mergeable_state``, a missing
    one and one GitHub has not worked out yet are no conflict.
    """
    if not _pr_number(number):
        _stop(MERGE_PULL_REQUEST_REFUSED)
    try:
        status, pull = _gh_json(['api', f'repos/{slug}/pulls/{number}', '--method', 'GET'])
    except ProjectGitError as error:
        if error.code == MERGE_UNCLEAR:
            _stop(PULL_REQUEST_UNREADABLE)
        raise
    if status != 0 or type(pull) is not dict or pull.get('number') != number:
        _stop(PULL_REQUEST_UNREADABLE)
    state, merged = pull.get('state'), pull.get('merged')
    if state == 'open' and merged is not True:
        pull_head = pull.get('head')
        if (_commit(head) and type(pull_head) is dict and pull_head.get('sha') == head and
                pull.get('mergeable_state') == 'dirty'):
            _stop(PULL_REQUEST_CONFLICT)
        return None
    if state != 'closed' or type(merged) is not bool:
        _stop(PULL_REQUEST_UNREADABLE)
    if not merged:
        _stop(PULL_REQUEST_CLOSED)
    return pull


def require_found_merge(target, pull, *, number, target_branch, head):
    """Return the ``ProjectMerge`` that ``pull`` shows, or refuse.

    ``pull`` is ``read_merged_pull_request``'s answer. The merge counts only
    from the target's branch in its registered repository, into
    ``target_branch`` of that repository, at exactly ``head`` and with a valid
    merge commit. No GitHub call is made.
    """
    if type(target) is not ProjectTarget or not _commit(head):
        _stop(_runner.INPUT_INVALID)
    if (type(pull) is not dict or pull.get('number') != number or
            pull.get('state') != 'closed' or pull.get('merged') is not True):
        _stop(PULL_REQUEST_UNREADABLE)
    pull_base, pull_head = pull.get('base'), pull.get('head')
    if (not _same_repository(pull_head, target.slug) or
            not _same_repository(pull_base, target.slug) or
            pull_head.get('ref') != target.branch):
        _stop(MERGE_PULL_REQUEST_REFUSED)
    try:
        project_policy_gate.require_target_branch(target_branch, pull_base.get('ref'))
    except Exception:
        _stop(TARGET_BRANCH_MISMATCH)
    if pull_head.get('sha') != head:
        _stop(FOUND_MERGE_HEAD_MISMATCH)
    if not _commit(pull.get('merge_commit_sha')):
        _stop(FOUND_MERGE_COMMIT_INVALID)
    return ProjectMerge(number, head, pull['merge_commit_sha'])


def project_export_runner(target):
    """Bind the registered paths. Use the returned callable as with export(id)."""
    if type(target) is not ProjectTarget:
        _stop(_runner.INPUT_INVALID)

    def export(commit):
        return _network.export_commit(target.root, target.common_dir, commit)

    return export


def project_publish_runner(target, *, identity):
    """Return ``runner(root, args)`` for ``target``; ``identity`` has no default.

    ``target`` is a ``ProjectTarget``; ``identity`` a
    ``project_git_runner.CommitIdentity``, the only source of a commit's
    author and committer. ``root`` must be the target's root.
    """
    if type(target) is not ProjectTarget or type(identity) is not _runner.CommitIdentity:
        _stop(_runner.INPUT_INVALID)
    origins = list(target.allowed_origins)

    def local(args, *, exit_answer=False):
        try:
            return _runner.run_project_git(
                target.root, target.common_dir, list(args), allowed_origins=origins,
                identity=identity if args[0] == 'commit' else None,
                allow_exit_1=exit_answer)
        except ProjectGitError as error:
            if (type(error) is ProjectGitError and error.code == _runner.GIT_FAILED and
                    type(error.exit_status) is int and error.exit_status != 0):
                return _runner.ProjectGitResult(b'', error.exit_status)
            raise

    def remote(operation, value, tested_head):
        where = (target.root, target.common_dir, target.slug, origins)
        if operation == 'ls-remote':
            head = _network.read_remote_head(*where, value)
            return b'' if head is None else f'{head}\trefs/heads/{value}\n'.encode('ascii')
        if operation == 'fetch':
            _network.fetch_commit(*where, value)
            return b''
        # The exact commit HEAD names; a failure to read it is raised, never
        # given back as the push's exit status.
        out = _runner.run_project_git(
            target.root, target.common_dir, ['rev-parse', '--verify', 'HEAD'],
            allowed_origins=origins).stdout
        commit = out.decode('ascii', 'replace').strip()
        if not _commit(commit) or out != f'{commit}\n'.encode('ascii'):
            _stop(HEAD_UNREADABLE)
        if tested_head is not None and commit != tested_head:
            _stop('PUBLISH_HEAD_MOVED')
        _network.push_commit(*where, commit, value)
        return b''

    def run(root, args, *, tested_head=None):
        if root != target.root:
            _stop(_runner.INPUT_INVALID)
        if (type(args) not in (list, tuple) or not args or
                any(type(item) is not str or '\0' in item for item in args)):
            _stop(ARGUMENTS_REFUSED)
        args = tuple(args)
        found = _remote_command(target, args)
        if found is not None:
            return _answer(args, stdout=remote(*found, tested_head))
        found = _local_command(args)
        if found is None:
            _stop(ARGUMENTS_REFUSED)
        command, exit_answer = found
        result = local(command, exit_answer=exit_answer)
        return _answer(args, result.exit_status, result.stdout)

    return run
