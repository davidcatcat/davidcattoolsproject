import os
from typing import NamedTuple, Optional

from . import test_profile

# #2793: fixed code for an unusable TestProfile.
TEST_PROFILE_INVALID = 'TEST_PROFILE_INVALID'


def _remote_test_profile():
    """The live default TestProfile, or None when it is unusable.

    Unusable: its provider is missing or raises, or the value is not a
    well-formed TestProfile. The caller then admits nothing; the default
    registry paths are never a fallback. A profile without a unittest entry is
    valid and admits nothing.
    """
    try:
        profile = test_profile.default_profile()
        if type(profile) is not test_profile.TestProfile or not profile.entries:
            return None
        for pattern, kind in profile.entries:
            if (type(pattern) is not re.Pattern or
                    not isinstance(pattern.pattern, str) or
                    not isinstance(kind, str) or kind not in ('unittest', 'script')):
                return None
    except Exception:
        return None
    return profile


def _remote_module_stem(profile, path):
    """Module stem when the profile classifies the whole path as unittest.

    The first matching entry decides (TestProfile.kind_for), so a script path
    is never admitted through a later unittest entry. The remote lowercase
    module-stem constraint applies on top of the profile.
    """
    if profile.kind_for(path) != 'unittest':
        return None
    name = path.rsplit('/', 1)[-1]
    if not name.endswith('.py') or _MODULE.fullmatch(name[:-3]) is None:
        return None
    return name[:-3]


def _declared_module_paths(profile, task):
    """(stem, path) for each declared Task path that names an admitted module."""
    developer = task.get('developer') if type(task.get('developer')) is dict else {}
    pairs = []
    for field in ('read_paths', 'write_paths'):
        paths = developer.get(field)
        if type(paths) is list:
            pairs.extend((_remote_module_stem(profile, path), path)
                         for path in paths if type(path) is str)
    return tuple(pair for pair in pairs if pair[0] is not None)


# #2573: the Darwin-only classifier and its Mac CI baseline cover this directory.
_DEFAULT_TESTS_PREFIX = 'tools/llmtool/tests/'


def _darwin_candidates(profile, task, required, extras):
    """Required stems that the Darwin-only classifier is allowed to judge.

    It reads the default tests directory, so every declared path the profile
    selects for a stem must be there. A PR-changed stem (extras) carries no
    path: it qualifies only when each unittest entry of the profile is a
    default registry entry, so no other directory can have selected it. Any
    doubt keeps the module required.
    """
    registry = {(pattern.pattern, pattern.flags)
                for pattern, kind in test_profile._DEFAULT_PROFILE.entries
                if kind == 'unittest'}
    elsewhere = {stem for stem, path in _declared_module_paths(profile, task)
                 if path != _DEFAULT_TESTS_PREFIX + stem + '.py'}
    if any(kind == 'unittest' and (pattern.pattern, pattern.flags) not in registry
           for pattern, kind in profile.entries):
        elsewhere.update(extras)
    return required - elsewhere


_MAC_MANIFEST = Path(__file__).resolve().parents[1] / 'ci' / 'mac-modules.txt'
_TESTS_DIR = Path(__file__).resolve().parents[1] / 'tests'


def _darwin_skip(decorator):
    """True only for unittest.skipUnless(sys.platform == 'darwin', ...)."""
    if not isinstance(decorator, ast.Call) or not decorator.args:
        return False
    func = decorator.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', None)
    test = decorator.args[0]
    return (name == 'skipUnless' and isinstance(test, ast.Compare) and
            len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq) and
            isinstance(test.left, ast.Attribute) and test.left.attr == 'platform' and
            isinstance(test.left.value, ast.Name) and test.left.value.id == 'sys' and
            len(test.comparators) == 1 and isinstance(test.comparators[0], ast.Constant) and
            test.comparators[0].value == 'darwin')


def _darwin_only_modules(stems, *, manifest=None, tests_dir=None):
    """#2573: test modules that are Darwin-only by design.

    Linux remote tests (EC2 and hosted) skip every test in such a module, so
    a receipt would count it as FAIL although nothing failed. A module counts
    only when every unittest TestCase class in it is listed in the Mac CI
    baseline manifest (ci/mac-modules.txt, always run by exact-head Mac CI)
    and carries skipUnless(sys.platform == 'darwin'), and it has no
    module-level test functions. The manifest and modules are read from the
    running llmtool checkout. Any read or parse doubt keeps the module in the
    remote set (fail closed).
    """
    manifest = _MAC_MANIFEST if manifest is None else Path(manifest)
    tests_dir = _TESTS_DIR if tests_dir is None else Path(tests_dir)
    try:
        listed = {line.partition('#')[0].strip()
                  for line in manifest.read_text(encoding='utf-8').splitlines()}
    except (OSError, UnicodeDecodeError):
        return frozenset()
    found = set()
    for stem in stems:
        if type(stem) is not str or not _MODULE.fullmatch(stem):
            continue
        try:
            tree = ast.parse((tests_dir / (stem + '.py')).read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue
        if any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and
               node.name.startswith('test') for node in tree.body):
            continue
        cases = [node for node in tree.body if isinstance(node, ast.ClassDef) and any(
            (isinstance(base, ast.Name) and base.id == 'TestCase') or
            (isinstance(base, ast.Attribute) and base.attr == 'TestCase')
            for base in node.bases)]
        if cases and all(f'{stem}.{node.name}' in listed and
                         any(map(_darwin_skip, node.decorator_list)) for node in cases):
            found.add(stem)
    return frozenset(found)


def _task_result_evidence(task):
    """The completion evidence of a Task, else its direct-result evidence."""
    completion = task.get('completion')
    evidence = completion.get('evidence') if type(completion) is dict else None
    if type(evidence) is dict and evidence.get('common_dir'):
        return evidence
    developer = task.get('developer')
    callback = developer.get('direct_result_callback') if type(developer) is dict else None
    callback_evidence = callback.get('evidence') if type(callback) is dict else None
    return callback_evidence if type(callback_evidence) is dict else evidence


def _pinned_module_names(task, profile):
    """#3662: test modules pinning the definitions this Task changed.

    The D6 registration names the base and the registered result head; the
    shared pinned search reads both revisions.  The registered head is used even
    when completion evidence has no result head yet or still names an older
    admitted repair head, because remote-test validates and tests the registered
    head.  A Task that names no D6 common directory, or a D6 location with no
    repository content, has no revision pair to compare, so the set is the
    complete empty set.  A bound D6 missing its executor, a registration without
    a required result SHA, a D6 whose registration cannot be read, or an
    incomplete search gives None, so the caller fails closed instead of running
    a shortened list.
    """
    try:
        completion = task.get('completion')
        evidence = _task_result_evidence(task)
        executor = completion.get('executor_task_id') if type(completion) is dict else None
        common_dir = evidence.get('common_dir') if type(evidence) is dict else None
        if type(common_dir) is not str or not common_dir:
            # The Task names no D6 location, so there is no revision pair to
            # compare: the pinned set is complete and empty.
            return ()
        if not os.path.isdir(common_dir):
            # No repository content is available at the recorded D6 location, so
            # there is no revision pair to compare (the same rule the D6 root
            # follows in task_advance._pinned_test_modules_for_repo).
            return ()
        if type(executor) is not str or not executor:
            # A bound D6 without its executor cannot be read.
            return None
        registration = read_d6_registration(executor, common_dir)
        root = getattr(registration, 'root', None)
        base = getattr(registration, 'source_sha', None)
        # The registration remote-test validates names the exact result head.
        # Completion evidence may still hold an older admitted repair head, so
        # the pinned set follows the registered head that is actually tested.
        head = getattr(registration, 'result_sha', None)
        if not all(type(value) is str and value for value in (root, base, head)):
            # A registration without its required result SHA cannot be compared.
            return None
        from . import pinned_scan_once, task_advance
        modules, code = pinned_scan_once.pinned_modules(
            root, base, head, profile,
            lambda: task_advance._pinned_test_modules_for_repo(
                root, base, head, profile=profile))
    except Exception:
        # A D6 that exists but cannot be read leaves the pinned set unknown.
        return None
    if code is not None or modules is None:
        return None
    return tuple(modules)


def _removed_module_names(task, profile):
    """#3989: declared stems whose every declared file the Task's change removed.

    The change is the one between the D6 base and the registered result head,
    the head remote-test validates and tests.  A file counts as removed only
    when it is tracked at the base and absent at the head.  No D6, an
    unreadable registration or an unreadable revision removes nothing, so the
    module stays required (never dropped on an unknown answer).
    """
    pairs = _declared_module_paths(profile, task)
    if not pairs:
        return frozenset()
    try:
        from . import remote_test_removed_modules as removed_modules
        completion = task.get('completion')
        evidence = _task_result_evidence(task)
        executor = completion.get('executor_task_id') if type(completion) is dict else None
        common_dir = evidence.get('common_dir') if type(evidence) is dict else None
        if (type(common_dir) is not str or not common_dir or not os.path.isdir(common_dir) or
                type(executor) is not str or not executor):
            return frozenset()
        registration = read_d6_registration(executor, common_dir)
        removed = removed_modules.removed_paths(
            getattr(registration, 'root', None), getattr(registration, 'source_sha', None),
            getattr(registration, 'result_sha', None), [path for _, path in pairs])
        return removed_modules.removed_stems(pairs, removed)
    except Exception:
        return frozenset()


HOSTED_RUN_NOT_LISTED = 'HOSTED_RUN_NOT_LISTED'
HOSTED_RUN_UNTRUSTED_MATCH = 'HOSTED_RUN_UNTRUSTED_MATCH'
_HOSTED_UNTRUSTED = HOSTED_RUN_UNTRUSTED_MATCH
HOSTED_WORKFLOW_NOT_FOUND = 'HOSTED_WORKFLOW_NOT_FOUND'
HOSTED_INPUT_REFUSED = 'HOSTED_INPUT_REFUSED'
HOSTED_RATE_LIMITED = 'HOSTED_RATE_LIMITED'
HOSTED_START_REFUSED = 'HOSTED_START_REFUSED'
_HOSTED_REFUSED_OUTCOME_CODES = {
    'WORKFLOW_DISABLED': HOSTED_WORKFLOW_DISABLED,
    'WORKFLOW_NOT_FOUND': HOSTED_WORKFLOW_NOT_FOUND,
    'INPUT_REFUSED': HOSTED_INPUT_REFUSED,
    'RATE_LIMITED': HOSTED_RATE_LIMITED,
    'OTHER': HOSTED_START_REFUSED,
}


class _HostedAnswer(NamedTuple):
    kind: str
    reason: Optional[str] = None
    run_id: Optional[int] = None


def _hosted_refusal_reason(message, status=None):
    """Only the status and error wording can distinguish causes for this endpoint."""
    message = message.strip().lower().rstrip('.')
    if re.search(r'\bworkflow\b.*\b(?:is|has been) disabled\b', message):
        return 'WORKFLOW_DISABLED'
    if (message == 'not found' or message.startswith('no ref found for') or
            re.search(r'\b(?:workflow|ref)\b.*\bnot found\b', message)):
        return 'WORKFLOW_NOT_FOUND'
    if (message.startswith(('unexpected input', 'invalid input', 'missing required input'))
            or re.search(r'\binput\b.*\b(?:required|not provided|invalid)\b', message)):
        return 'INPUT_REFUSED'
    if status == '429' or (
            status in ('403', None) and
            re.search(r'\b(?:rate[- ]?limit|too many requests)\b', message)):
        return 'RATE_LIMITED'
    return 'OTHER'


def _hosted_answer(code, stdout, stderr):
    """Reduce bounded gh output here. Never propagate text or parser errors."""
    unknown = _HostedAnswer('NO_ANSWER')
    if code == 0 and not stdout:
        return _HostedAnswer('ACCEPTED')
    if code not in (0, 1):
        return unknown

    def unique_object(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    def invalid_constant(value):
        raise ValueError

    try:
        data = json.loads(stdout.decode('utf-8'), object_pairs_hook=unique_object,
                          parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        return unknown
    if type(data) is not dict:
        return unknown
    if code == 0:
        if 'message' in data or 'errors' in data or 'status' in data:
            return unknown
        if not data:
            return _HostedAnswer('ACCEPTED')
        run_id = data.get('workflow_run_id')
        if type(run_id) is int and run_id > 0:
            return _HostedAnswer('ACCEPTED', run_id=run_id)
        return unknown

    # A failed command alone proves nothing. Require a complete API error
    # and corroborate a client error via its status or gh's HTTP diagnostic.
    message = data.get('message')
    if type(message) is not str or not message.strip() or 'workflow_run_id' in data:
        return unknown
    diagnostic = re.fullmatch(rb'gh: [^\r\n]+ \(HTTP ([0-9]{3})\)', stderr.strip())
    status = diagnostic[1].decode('ascii') if diagnostic else None
    if 'status' in data:
        if type(data['status']) not in (int, str):
            return unknown
        if status and str(data['status']) != status:
            return unknown
        status = str(data['status'])
    if not status or not re.fullmatch(r'4[0-9]{2}', status) or status == '408':
        return unknown
    return _HostedAnswer('REFUSED', reason=_hosted_refusal_reason(message, status=status))


def _hosted_title_matches(run, nonce):
    """True when the run's title carries this request's name."""
    return (isinstance(run, dict) and
            run.get('display_title') == _HOSTED_TITLE_PREFIX + nonce)


def _hosted_run_matches(run, nonce):
    """True when a run passes every check the listing lookup applies on main."""
    if not isinstance(run, dict):
        return False
    if not _hosted_title_matches(run, nonce):
        return False
    if run.get('head_branch') != 'main':
        return False
    if run.get('path') != _HOSTED_WORKFLOW_PATH:
        return False
    actors = _hosted_actors()
    actor = run.get('actor')
    if not isinstance(actor, dict) or actor.get('login') not in actors:
        return False
    triggering = run.get('triggering_actor')
    return (isinstance(triggering, dict) and
            triggering.get('login') in actors)


def _hosted_identity_run(run_id, nonce, *, get=None):
    """Read the one run named by a dispatch answer and trust it only if it matches."""
    if type(run_id) is not int or run_id <= 0:
        return None
    if type(nonce) is not str or not _NONCE.fullmatch(nonce):
        return None
    if get is None:
        get = _github_get
    try:
        run = get(f'actions/runs/{run_id}')
    except Exception:
        return None
    if not _hosted_run_matches(run, nonce):
        return None
    if type(run.get('id')) is not int or run.get('id') != run_id:
        return None
    if run.get('event') != 'workflow_dispatch':
        return None
    return run


def _hosted_start_answer(store, task_id, entry, sha, ref, modules, nonce, post, get):
    """Act on a dispatch answer: a named refusal stops, a valid identity is adopted."""
    status, answer = _hosted_dispatch_answer(sha, ref, modules, nonce, post=post)
    if answer.kind == 'REFUSED' and answer.reason in _HOSTED_REFUSED_OUTCOME_CODES:
        code = _HOSTED_REFUSED_OUTCOME_CODES[answer.reason]
        store.update_remote_test_dispatch(task_id, nonce, state='ABANDONED')
        entry['state'] = 'ABANDONED'
        return ('OUTCOME', 'UNAVAILABLE', code, None)
    if status == 'UNCONFIRMED':
        return ('OUTCOME', 'UNAVAILABLE', 'HOSTED_DISPATCH_UNCONFIRMED', nonce)
    if answer.kind == 'ACCEPTED' and answer.run_id is not None:
        run = _hosted_identity_run(answer.run_id, nonce, get=get)
        if run is not None:
            run_id = int(run['id'])
            store.update_remote_test_dispatch(task_id, nonce, state='RUN_FOUND', run_id=run_id)
            entry['state'] = 'RUN_FOUND'
            entry['run_id'] = run_id
            return ('RUN', run, nonce)
    return None


def _hosted_find_run(nonce, *, get=None):
    """Find the single matching workflow run for the given nonce.

    Reads bounded pages of the workflow's run listing so a run of this request
    beyond the first page is still found within ``_HOSTED_PAGE_LIMIT``.
    """
    if type(nonce) is not str or not _NONCE.fullmatch(nonce):
        raise ValueError('Invalid nonce')
    if get is None:
        get = _github_get
    workflow_file = _HOSTED_WORKFLOW_PATH.rsplit('/', 1)[-1]
    base = f'actions/workflows/{workflow_file}/runs?event=workflow_dispatch&branch=main'
    kept = []
    untrusted = False
    seen = 0
    total_count = None
    for page in range(1, _HOSTED_PAGE_LIMIT + 1):
        path = f'{base}&per_page=100&page={page}'
        try:
            data = get(path)
        except Exception:
            return 'UNREADABLE'
        if not isinstance(data, dict):
            return 'UNREADABLE'
        page_total = data.get('total_count')
        if page_total is not None:
            if (type(page_total) is not int or
                    isinstance(page_total, bool) or page_total < 0):
                return 'UNREADABLE'
            total_count = page_total
        runs = data.get('workflow_runs')
        if not isinstance(runs, list):
            return 'UNREADABLE'
        for run in runs:
            if not isinstance(run, dict):
                return 'UNREADABLE'
            if _hosted_run_matches(run, nonce):
                kept.append(run)
            elif _hosted_title_matches(run, nonce):
                untrusted = True
        seen += len(runs)
        if len(kept) > 1:
            return 'AMBIGUOUS'
        if not runs:
            break
        if total_count is not None:
            if seen >= total_count:
                break
        elif len(runs) < 100:
            break
    if len(kept) == 1:
        return kept[0]
    if len(kept) == 0:
        # A miss is a confirmed absence only when the listing reported its
        # count; a response without total_count is unreadable, not a miss.
        if total_count is None:
            return 'UNREADABLE'
        if untrusted:
            return HOSTED_RUN_UNTRUSTED_MATCH
        return None
    return 'AMBIGUOUS'


def _hosted_waiting_disabled(store, task_id, entry, get=None):
    """#3662: end a waiting dispatched start when its workflow is not active."""
    state = _hosted_workflow_state(get=get)
    if state is None or state == 'active':
        return None
    nonce = entry['nonce']
    store.update_remote_test_dispatch(task_id, nonce, state='ABANDONED')
    entry['state'] = 'ABANDONED'
    return ('OUTCOME', 'UNAVAILABLE', HOSTED_WORKFLOW_DISABLED, None)


def _hosted_not_listed(store, task_id, task, *, executor_task, sha, modules):
    """Record an accepted request's unlisted miss once per dispatch, not per read."""
    current = task
    try:
        fetched = store.get(task_id)
        if isinstance(fetched, dict):
            current = fetched
    except Exception:
        pass
    outcomes = current.get('remote_test_outcomes') if isinstance(current, dict) else None
    wanted = sorted({item for item in modules
                     if type(item) is str and _MODULE.fullmatch(item)})[:32]
    for item in reversed(outcomes if isinstance(outcomes, list) else ()):
        if (not isinstance(item, dict) or item.get('executor_task') != executor_task or
                item.get('sha') != sha or item.get('modules') != wanted):
            continue
        if item.get('result') == 'UNAVAILABLE' and item.get('code') == HOSTED_RUN_NOT_LISTED:
            return {'result': 'UNAVAILABLE', 'code': HOSTED_RUN_NOT_LISTED,
                    'outcome': item, 'persisted': True, 'event_id': None}
        break
    return _record_outcome(store, task_id, task, result='UNAVAILABLE',
                           code=HOSTED_RUN_NOT_LISTED, executor_task=executor_task,
                           sha=sha, modules=modules)


def remote_required_modules(task, extra_modules=(), pinned_modules=None):
    """Task test modules a Linux remote receipt must cover (#2573, #2491, #3662).

    extra_modules are the exact-head test modules the PR adds or changes.
    pinned_modules are the test modules pinning a production definition this
    Task changed; when omitted they are derived from the Task's D6.  Darwin-only
    modules the profile selects in the default tests directory are left to the
    exact-head Mac CI merge gate.  #3989: a declared module whose file the
    Task's own change removed (tracked at the D6 base, absent at the tested
    head) is not required unless it is also a PR-changed or pinned module.
    None means the set is unknown, never empty.
    """
    profile = _remote_test_profile()
    if profile is None:
        return None
    extras = {module for module in extra_modules
              if type(module) is str and _MODULE.fullmatch(module)}
    pinned = (_pinned_module_names(task, profile) if pinned_modules is None
              else pinned_modules)
    if pinned is None:
        return None
    pinned = {module for module in pinned
              if type(module) is str and _MODULE.fullmatch(module)}
    declared = set(_task_path_modules(task, profile))
    declared -= _removed_module_names(task, profile) - extras - pinned
    required = extras.union(pinned).union(declared)
    # #3662: a pinned Darwin-only module is left to the Mac gate exactly as a
    # PR-changed Darwin-only module is.
    darwin = _darwin_only_modules(
        _darwin_candidates(profile, task, required, extras | pinned))
    return tuple(module for module in sorted(required) if module not in darwin)


def _pr_changed_test_modules_for_admission(number, head):
    """PR added or changed test modules when exact-head data is readable, else ().

    #2491: remote-test admission only widens with this set. A missing or
    unreadable PR file list is never an admission refusal; the declared modules
    are used instead, while the pre-review EC2 gate fails closed.
    #2793: only a module with a present path that the ordered TestProfile
    classifies as unittest widens admission.
    """
    profile = _remote_test_profile()
    if profile is None:
        return ()
    listed = []

    def read(path):
        value = _github_get(path)
        if path.startswith(f'pulls/{number}/files?') and type(value) is list:
            listed.extend(value)
        return value

    try:
        from . import task_advance
        snapshot = read(f'pulls/{number}')
        modules, code = task_advance._pr_changed_test_modules(
            number, head, read, snapshot if type(snapshot) is dict else None,
            profile=profile)
        if code is not None:
            return ()
        runnable = {_remote_module_stem(profile, item['filename'])
                    for item in listed if item.get('status') != 'removed'}
    except Exception:
        return ()
    return tuple(module for module in modules if module in runnable)
