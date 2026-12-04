"""#3364 package B: ``llmtool task supersede-closure``.

A PR closed without merge can leave Tasks open after their work has clearly been
replaced; they keep D6s and board rows alive. This PM command ends such Tasks.

It is a dry run unless ``--execute`` is given. ``--max-tasks`` lowers the per-run
cap (never raises it above ``MAX_CAP``). A Task is selected only when ALL hold:

1. it belongs to the caller's PM session;
2. its bound PR is CLOSED and not merged. The bound PR is the Task's own
   ``published_pr``; for a repair, PSC or review Task it is the PR of the Task it
   repairs (a ``review_repair_claims`` entry naming it) or continues (its
   ``continues`` link), never found by branch name;
3. its successor PR merged (a Task whose ``lineage.replaces`` names this Task, a
   Task of its continuation chain or its claim owner published a different PR that
   is MERGED) or its Issue is CLOSED. The Issue is the Task's own, else that of the
   Task the bound PR came from (the claim owner for a repair Task);
4. no other Task continues it;
5. its lineage is ended (CLOSED, DROPPED, STOPPED, FAILED_FINAL) or absent;
6. no open Task names it in ``lineage.replaces`` (open means not terminal, whatever
   its lineage state);
7. it is not already terminal (ABANDONED or COMPLETED).

A selected Task is ended through ``TaskStore.abandon`` with one fixed reason. No
state or record field is added. GitHub is only read (PR state, merged state,
Issue state) through the verified AI ``gh`` runner of task_update_branch; any read
doubt skips the Task and is counted. Git, a D6 and GitHub are never written.

Refusal codes (printed alone, exit 1): the pm_caller codes,
SUPERSEDE_CLOSURE_LIMIT_INVALID, SUPERSEDE_CLOSURE_STORE_UNREADABLE and
SUPERSEDE_CLOSURE_REPO_UNKNOWN. Per-Task refusals are counted by code in the
report: SUPERSEDE_CLOSURE_STORE_DOUBT, SUPERSEDE_CLOSURE_PR_AMBIGUOUS,
SUPERSEDE_CLOSURE_CHAIN_UNREADABLE, SUPERSEDE_CLOSURE_GH_UNREADABLE,
SUPERSEDE_CLOSURE_TASK_CHANGED and SUPERSEDE_CLOSURE_ABANDON_FAILED (or the
store's own refusal code, such as TASK_RECORD_CHANGED when the record changed between
the fresh scan and the write, or the continues-lock code when the lock cannot be taken).

Execute takes the store-wide continues lock that ``record-pm --continues`` holds,
re-scans the whole store under it and re-checks the cross-Task rules (continued,
open replacer, bound PR, record digest) before the abandonment, so a Task created
after the first scan cannot be missed.
"""

import contextlib
import json
import re
import sys

from . import lineage_counts, pm_caller, task_status
from .task_update_branch import _SLUG, _default_gh_runner, _trusted_repo_slug

DEFAULT_CAP = 20
MAX_CAP = 20
MAX_CHAIN = lineage_counts.MAX_CHAIN   # the continuation-chain bound check_continues enforces
MAX_SUCCESSOR_READS = 8
MAX_FOREIGN_LISTED = 20

LIMIT_INVALID = 'SUPERSEDE_CLOSURE_LIMIT_INVALID'
STORE_UNREADABLE = 'SUPERSEDE_CLOSURE_STORE_UNREADABLE'
REPO_UNKNOWN = 'SUPERSEDE_CLOSURE_REPO_UNKNOWN'
STORE_DOUBT = 'SUPERSEDE_CLOSURE_STORE_DOUBT'
PR_AMBIGUOUS = 'SUPERSEDE_CLOSURE_PR_AMBIGUOUS'
CHAIN_UNREADABLE = 'SUPERSEDE_CLOSURE_CHAIN_UNREADABLE'
GH_UNREADABLE = 'SUPERSEDE_CLOSURE_GH_UNREADABLE'
TASK_CHANGED = 'SUPERSEDE_CLOSURE_TASK_CHANGED'
ABANDON_FAILED = 'SUPERSEDE_CLOSURE_ABANDON_FAILED'

REASON_TEMPLATE = ('supersede closure: PR #{pr} was closed without merge and its '
                   'work was replaced')

_LINEAGE_END_STATES = ('CLOSED', 'DROPPED', 'STOPPED', 'FAILED_FINAL')
_TERMINAL_STATES = ('ABANDONED', 'COMPLETED')
_HEX32 = re.compile(r'[0-9a-f]{32}')
_CODE = re.compile(r'[A-Z][A-Z0-9_]{0,63}')


def _print(result, stdout):
    stream = sys.stdout if stdout is None else stdout
    stream.write(json.dumps(result, ensure_ascii=True, sort_keys=True,
                            separators=(',', ':')) + '\n')


def _hex32(value):
    return type(value) is str and _HEX32.fullmatch(value) is not None


def _pr_number(value):
    return type(value) is int and not isinstance(value, bool) and 1 <= value <= 9999999


def _issue_number(value):
    return type(value) is int and not isinstance(value, bool) and 1 <= value <= 2 ** 31 - 1


def _terminal(record):
    return task_status.derive_state(record) in _TERMINAL_STATES


def _lineage_state(record):
    line = record.get('lineage')
    return line.get('state') if type(line) is dict else None


def _own_pr(record):
    published = record.get('published_pr')
    if type(published) is dict and _pr_number(published.get('pr')):
        return published['pr']
    return None


class _Scan:
    """Every readable Task record once, plus the links between them."""

    def __init__(self, store):
        self.records = {}
        self.doubt = False
        self.claim_prs = {}      # repair Task ID -> set of PRs its claims name
        self.continued = set()   # IDs that another Task continues
        self.replaced_by_open = set()  # IDs an open Task names in replaces
        self.claim_owners = {}   # repair Task ID -> set of Tasks whose claims name it
        self.replacer_prs = {}   # replaced Task ID -> PRs published by Tasks replacing it
        for task_id in list(store.task_ids()):
            try:
                record = store.get(task_id)
            except Exception:
                self.doubt = True
                continue
            if type(record) is not dict or record.get('task_id') != task_id:
                self.doubt = True
                continue
            self.records[task_id] = record
        for task_id, record in self.records.items():
            self._link(task_id, record)

    def _link(self, task_id, record):
        previous = record.get('continues')
        if previous is not None:
            if _hex32(previous):
                self.continued.add(previous)
            else:
                self.doubt = True
        claims = record.get('review_repair_claims')
        if claims is not None:
            if type(claims) is not list:
                self.doubt = True
            else:
                for claim in claims:
                    if (type(claim) is not dict or not _hex32(claim.get('repair_task_id'))
                            or not _pr_number(claim.get('pr'))):
                        self.doubt = True
                        continue
                    self.claim_prs.setdefault(claim['repair_task_id'], set()).add(claim['pr'])
                    self.claim_owners.setdefault(claim['repair_task_id'], set()).add(task_id)
        line = record.get('lineage')
        if line is not None:
            replaces = line.get('replaces') if type(line) is dict else None
            if type(replaces) is not list:
                self.doubt = True
            else:
                pr = _own_pr(record)
                for item in replaces:
                    if not _hex32(item):
                        continue
                    # An ended lineage does not end the Task: every nonterminal
                    # replacer is an open Task that still names the replaced one.
                    if not _terminal(record):
                        self.replaced_by_open.add(item)
                    if pr is not None:
                        self.replacer_prs.setdefault(item, set()).add(pr)

    def bound_pr(self, task_id):
        """(pr, origin record, code, ids): the PR the Task is bound to, by claim or link.

        origin is the record the PR came from: the Task itself or a Task it continues
        when that Task published the PR, else the one Task whose claim names the
        repair Task (the claim owner, which carries the Issue). ids holds every Task
        of the walk plus that claim owner: the Tasks a successor may replace.
        """
        seen, current = set(), task_id
        for _ in range(MAX_CHAIN):
            if current in seen:
                return None, None, CHAIN_UNREADABLE, set()
            seen.add(current)
            record = self.records.get(current)
            if record is None:
                return None, None, CHAIN_UNREADABLE, set()
            claimed = set(self.claim_prs.get(current, ()))
            own = _own_pr(record)
            prs = set(claimed)
            if own is not None:
                prs.add(own)
            if len(prs) > 1:
                return None, None, PR_AMBIGUOUS, set()
            if prs:
                if own is not None:
                    return next(iter(prs)), record, None, seen
                owners = self.claim_owners.get(current, set())
                if len(owners) != 1:
                    return None, None, PR_AMBIGUOUS, set()
                owner = self.records.get(next(iter(owners)))
                if owner is None:
                    return None, None, CHAIN_UNREADABLE, set()
                return next(iter(prs)), owner, None, seen | {owner['task_id']}
            previous = record.get('continues')
            if previous is None:
                return None, None, None, set()
            current = previous
        return None, None, CHAIN_UNREADABLE, set()


class _Reader:
    """Read-only GitHub reads through the gh runner; None is a read doubt."""

    def __init__(self, gh_runner, repo):
        self.gh_runner = gh_runner
        self.repo = repo
        self.prs = {}
        self.issues = {}

    def _json(self, args):
        try:
            result = self.gh_runner(args)
        except Exception:
            return None
        if getattr(result, 'returncode', 1) != 0:
            return None
        output = getattr(result, 'stdout', None)
        if type(output) is bytes:
            try:
                output = output.decode('utf-8')
            except UnicodeDecodeError:
                return None
        if type(output) is not str:
            return None
        try:
            value = json.loads(output)
        except ValueError:
            return None
        return value if type(value) is dict else None

    def pr_state(self, pr):
        """'OPEN', 'CLOSED' (not merged) or 'MERGED'; None on any doubt."""
        if pr not in self.prs:
            value = self._json(['pr', 'view', str(pr), '--repo', self.repo,
                                '--json', 'state,mergedAt'])
            state = None
            if (value is not None and 'mergedAt' in value and
                    value.get('state') in ('OPEN', 'CLOSED', 'MERGED')):
                merged_at = value['mergedAt']
                if merged_at is not None and type(merged_at) is not str:
                    state = None
                elif value['state'] == 'CLOSED' and merged_at is not None:
                    state = None   # contradictory read: a doubt
                elif value['state'] == 'MERGED' and merged_at is None:
                    state = None
                else:
                    state = value['state']
            self.prs[pr] = state
        return self.prs[pr]

    def issue_state(self, issue):
        """'OPEN' or 'CLOSED'; None on any doubt."""
        if issue not in self.issues:
            value = self._json(['issue', 'view', str(issue), '--repo', self.repo,
                                '--json', 'state'])
            state = value.get('state') if value is not None else None
            self.issues[issue] = state if state in ('OPEN', 'CLOSED') else None
        return self.issues[issue]


def _refusal_code(exc):
    code = getattr(exc, 'task_store_error_code', None)
    if type(code) is str and _CODE.fullmatch(code):
        return code
    return ABANDON_FAILED


def _lock_code(exc):
    code = getattr(exc, 'continues_code', None)
    if type(code) is str and _CODE.fullmatch(code):
        return code
    return ABANDON_FAILED


def _end_locked(store, task_id, record, pr, caller_key):
    """End one selected Task under the continues lock; None on success, else a code.

    record-pm --continues creates a Task under the same lock, so after a fresh
    store-wide scan taken while holding it no Task can appear unseen before the
    abandonment. The cross-Task rules and the candidate's own record are checked
    again on that scan; any change or doubt ends nothing.
    """
    from . import lineage_counts
    stack = contextlib.ExitStack()
    try:
        stack.enter_context(lineage_counts.continues_lock(store))
    except Exception as exc:
        return _lock_code(exc)
    with stack:
        try:
            fresh = _Scan(store)
        except Exception:
            return STORE_DOUBT
        if fresh.doubt:
            return STORE_DOUBT
        current = fresh.records.get(task_id)
        if (current is None or current.get('pm_session_id') != caller_key or
                current.get('record_sha256') != record.get('record_sha256')):
            return TASK_CHANGED
        if (_terminal(current) or task_id in fresh.continued or
                task_id in fresh.replaced_by_open):
            return TASK_CHANGED
        if fresh.bound_pr(task_id)[0] != pr:
            return TASK_CHANGED
        digest = current.get('record_sha256')
        if type(digest) is not str or re.fullmatch(r'[0-9a-f]{64}', digest) is None:
            return TASK_CHANGED
        try:
            # The writer re-reads the record and refuses (TASK_RECORD_CHANGED) unless
            # it is still the exact version this fresh scan selected.
            store.abandon(task_id, pm_session_id=caller_key,
                          reason=REASON_TEMPLATE.format(pr=pr),
                          expected_record_sha256=digest)
        except Exception as exc:
            return _refusal_code(exc)
        return None


def _evaluate(task_id, record, scan, reader):
    """('SELECT', pr) | ('UNCHANGED', None) | ('REFUSED', code) for one own Task."""
    if _terminal(record):
        return 'UNCHANGED', None
    if _lineage_state(record) is not None and _lineage_state(record) not in _LINEAGE_END_STATES:
        return 'UNCHANGED', None
    if task_id in scan.continued or task_id in scan.replaced_by_open:
        return 'UNCHANGED', None
    if scan.doubt:
        return 'REFUSED', STORE_DOUBT
    pr, origin, code, replaced = scan.bound_pr(task_id)
    if code is not None:
        return 'REFUSED', code
    if pr is None:
        return 'UNCHANGED', None
    state = reader.pr_state(pr)
    if state is None:
        return 'REFUSED', GH_UNREADABLE
    if state != 'CLOSED':
        return 'UNCHANGED', None
    issue = record.get('issue') if _issue_number(record.get('issue')) else origin.get('issue')
    if _issue_number(issue):
        issue_state = reader.issue_state(issue)
        if issue_state is None:
            return 'REFUSED', GH_UNREADABLE
        if issue_state == 'CLOSED':
            return 'SELECT', pr
    # A successor is proof only through the replaces link: a Task replacing this Task
    # (or a Task of its continuation chain or claim owner) published the PR.
    found = set()
    for replaced_id in replaced:
        found |= scan.replacer_prs.get(replaced_id, set())
    candidates = sorted(found - {pr}, reverse=True)
    for successor in candidates[:MAX_SUCCESSOR_READS]:
        successor_state = reader.pr_state(successor)
        if successor_state is None:
            return 'REFUSED', GH_UNREADABLE
        if successor_state == 'MERGED':
            return 'SELECT', pr
    if len(candidates) > MAX_SUCCESSOR_READS:
        return 'REFUSED', GH_UNREADABLE
    return 'UNCHANGED', None


def run_task_supersede_closure(args, *, store=None, gh_runner=None, stdout=None,
                               environ=None, state_root=None, repo_slug=None):
    """CLI entry for ``task supersede-closure``; returns the exit status."""
    execute = bool(getattr(args, 'execute', False))
    mode = 'EXECUTE' if execute else 'DRY_RUN'
    try:
        caller_key = pm_caller.resolve_caller_session(
            getattr(args, 'pm_session', None), environ)
        code = pm_caller.fence_refusal_code(caller_key, state_root=state_root)
        if code is not None:
            raise pm_caller.PMCallerRefused(code)
    except pm_caller.PMCallerRefused as exc:
        _print(pm_caller.refusal(None, exc.code), stdout)
        return 1
    cap = getattr(args, 'max_tasks', DEFAULT_CAP)
    if type(cap) is not int or isinstance(cap, bool) or not 1 <= cap <= MAX_CAP:
        _print({'mode': mode, 'code': LIMIT_INVALID}, stdout)
        return 1
    repo = _trusted_repo_slug() if repo_slug is None else repo_slug
    if type(repo) is not str or _SLUG.fullmatch(repo) is None:
        _print({'mode': mode, 'code': REPO_UNKNOWN}, stdout)
        return 1
    if store is None:
        from .task_store import TaskStore
        store = TaskStore()
    try:
        scan = _Scan(store)
    except Exception:
        _print({'mode': mode, 'code': STORE_UNREADABLE}, stdout)
        return 1
    reader = _Reader(_default_gh_runner if gh_runner is None else gh_runner, repo)

    visited = unchanged = deferred = 0
    refusals, listed, foreign = {}, [], []
    foreign_count = 0
    ended = 0
    for task_id in sorted(scan.records):
        record = scan.records[task_id]
        if record.get('pm_session_id') != caller_key:
            # Every Task of another session (or of none) is left alone and reported,
            # whatever its state or bound PR.
            foreign_count += 1
            if len(foreign) < MAX_FOREIGN_LISTED:
                foreign.append(task_id)
            continue
        visited += 1
        verdict, detail = _evaluate(task_id, record, scan, reader)
        if verdict == 'UNCHANGED':
            unchanged += 1
            continue
        if verdict == 'REFUSED':
            refusals[detail] = refusals.get(detail, 0) + 1
            continue
        if len(listed) >= cap:
            deferred += 1
            continue
        if not execute:
            listed.append(task_id)
            continue
        code = _end_locked(store, task_id, record, detail, caller_key)
        if code is not None:
            refusals[code] = refusals.get(code, 0) + 1
            continue
        listed.append(task_id)
        ended += 1
    if ended:
        # The same sweep task abandon runs after it ends a Task.
        from . import gw_agent_sessions
        gw_agent_sessions.sweep_quietly(store)
    _print({'mode': mode, 'cap': cap, 'visited': visited,
            'ended': ended, 'would_end': 0 if execute else len(listed),
            'task_ids': listed, 'unchanged': unchanged, 'deferred': deferred,
            'refusals': refusals,
            'foreign': {'count': foreign_count, 'task_ids': foreign}}, stdout)
    return 0
