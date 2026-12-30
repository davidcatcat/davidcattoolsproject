"""Read-only board document built from the Task store.

Only Task records whose files changed in the last seven days are cards. A
record is read again only when its own file or a repair Task it names changed.
The module writes nothing, starts no program and uses no network.
"""

import os
import re
import threading
import unicodedata
from datetime import datetime, timedelta, timezone

from . import idle_route_reminder, task_index

SCHEMA_VERSION = 1
MAX_CARDS = 200
WINDOW_DAYS = 7
PROBLEM_STORE_UNREADABLE = 'STORE_UNREADABLE'
STEP_QUEUED = 'QUEUED'
STEP_DONE = 'DONE'
STEP_RECORD_UNREADABLE = idle_route_reminder.STEP_RECORD_UNREADABLE
_UTC_SECONDS = '%Y-%m-%dT%H:%M:%SZ'
_HEX32 = re.compile(r'[0-9a-f]{32}')

COLUMNS = (
    {'key': 'queued', 'title': 'Queued'},
    {'key': 'developing', 'title': 'Developing'},
    {'key': 'testing', 'title': 'Testing'},
    {'key': 'review', 'title': 'Review'},
    {'key': 'repair', 'title': 'Repair'},
    {'key': 'merge', 'title': 'Merge'},
    {'key': 'attention', 'title': 'Attention'},
    {'key': 'done', 'title': 'Done'},
)
COLUMN_KEYS = tuple(column['key'] for column in COLUMNS)

STEP_COLUMNS = {
    'DEVELOPER_RUNNING': 'developing',
    'PUBLISH': 'testing',
    'RUN_REMOTE_TEST': 'testing',
    'DISPATCH_REVIEW': 'review',
    'REVIEW_REDISPATCH': 'review',
    'REVIEW_OUTCOME_UNKNOWN': 'review',
    'RECORD_REVIEW_RESULT': 'review',
    'WAITING_REPAIR': 'repair',
    'REPAIR_REVIEW': 'repair',
    'REPAIR_RETRY': 'repair',
    'RUN_TASK_COMPLETE': 'merge',
    'READY_FOR_INTEGRATION': 'merge',
}

NOTES = {
    STEP_QUEUED: 'Waiting for a Developer.',
    STEP_DONE: 'This Task is finished.',
    'DEVELOPER_RUNNING': 'The Developer is running.',
    'PUBLISH': 'The Developer result is being published.',
    'RUN_REMOTE_TEST': 'Remote tests are running.',
    'DISPATCH_REVIEW': 'A review is being dispatched.',
    'REVIEW_REDISPATCH': 'A review is being dispatched again.',
    'REVIEW_OUTCOME_UNKNOWN': 'The review is running or its outcome is unknown.',
    'RECORD_REVIEW_RESULT': 'The review result is being recorded.',
    'WAITING_REPAIR': 'A repair is running.',
    'REPAIR_REVIEW': 'A repair is due.',
    'REPAIR_RETRY': 'A repair retry is due.',
    'RUN_TASK_COMPLETE': 'The Task is being completed.',
    'READY_FOR_INTEGRATION': 'The Task is ready for integration.',
    STEP_RECORD_UNREADABLE: 'The Task record could not be read.',
    'DEVELOPER_ATTENTION': 'The Developer needs attention.',
    'REVIEWER_ATTENTION': 'The Reviewer needs attention.',
    'NEEDS_ATTENTION': 'The Task needs attention.',
    'WAITING_OWNER': 'The Task is waiting for the Owner.',
    'REVIEW_UNUSABLE_STOPPED': 'The review stopped and needs attention.',
    'REVIEW_NOT_POSTED': 'The review result was not posted.',
    'REVIEW_NO_CODE_FINDING': 'The review found no code to repair.',
    'WAITING_DISPUTE': 'A review dispute is open.',
    'DEVELOPER_START_FAILED': 'The Developer failed to start.',
    'REPAIR_OUTCOME_UNKNOWN': 'The repair outcome is unknown.',
    'PR_MERGED_NO_REVIEW': 'The pull request is merged without a review.',
    'REVIEW_CLAIM_STATE_UNKNOWN': 'The review claim state is unknown.',
    'REVIEW_CLAIMS_AMBIGUOUS': 'The review claims are ambiguous.',
    'REVIEW_CLAIM_REFUSED': 'The review claim was refused.',
    'REPAIR_CLAIM_NOT_LIVE': 'The repair claim is not live.',
    'REPAIR_TASK_RECORD_UNAVAILABLE': 'The repair Task record is unavailable.',
}

_CACHE = {}
_CACHE_LOCK = threading.Lock()


def _utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def record_key(store, task_id):
    """The record file key from task_index.record_key."""
    return task_index.record_key(store, task_id)


def task_step(record, read_child):
    """The next step from idle_route_reminder.task_step."""
    return idle_route_reminder.task_step(record, read_child)


def _is_finished(record):
    return idle_route_reminder._is_finished(record)


def _document(generated_at, problem, cards):
    return {
        'schema_version': SCHEMA_VERSION,
        'generated_at': generated_at,
        'problem': problem,
        'columns': [dict(column) for column in COLUMNS],
        'cards': cards,
    }


def _text(value):
    return value if type(value) is str else None


def _title(record):
    request = record.get('request')
    if type(request) is not str:
        return None
    text = request.strip()
    if not text:
        return None
    first = text.splitlines()[0]
    cleaned = ''.join(ch for ch in first if unicodedata.category(ch) != 'Cc').strip()
    return cleaned[:120] if cleaned else None


def _pr_number(record):
    published = record.get('published_pr')
    if type(published) is dict:
        number = published.get('pr')
        if type(number) is int and not isinstance(number, bool):
            return number
    completion = record.get('completion')
    if type(completion) is dict:
        evidence = completion.get('evidence')
        if type(evidence) is dict:
            review_ci = evidence.get('review_pr_ci')
            if type(review_ci) is dict:
                number = review_ci.get('pr_number')
                if type(number) is int and not isinstance(number, bool):
                    return number
    for key in ('review_dispatch_claim', 'review_repair_claims'):
        items = record.get(key)
        if type(items) is dict:
            items = [items]
        if type(items) is list:
            for item in reversed(items):
                if type(item) is dict:
                    number = item.get('pr')
                    if type(number) is int and not isinstance(number, bool):
                        return number
    return None


def _check_repair_id(record):
    """The Task ID of a project's check repair (#5112), or None."""
    entry = record.get('project_check_repair')
    repair_id = entry.get('repair_task_id') if type(entry) is dict else None
    return repair_id if type(repair_id) is str and _HEX32.fullmatch(repair_id) else None


def _check_repair_step(record, read_child):
    """The step a check repair (#5112, #5187) of the present head gives a Task, or None.

    None also when the repair ended: the next advance decides as without one. A
    result over the published head is what the next advance publishes.
    """
    if 'project_check_repair' not in record:
        return None
    repair_id = _check_repair_id(record)
    if repair_id is None:
        return STEP_RECORD_UNREADABLE
    from . import task_advance, task_store
    if task_store.check_repair_at_head(record) is None:
        return None
    try:
        state = task_advance.derive_repair_state(read_child(repair_id))
    except Exception:
        return 'REPAIR_TASK_RECORD_UNAVAILABLE'
    return {'PENDING': 'WAITING_REPAIR', 'RUNNING': 'WAITING_REPAIR',
            'START_FAILED': 'DEVELOPER_START_FAILED',
            'UNKNOWN': 'REPAIR_OUTCOME_UNKNOWN',
            'RESPONDED': (None if record.get('published_pr') is None
                          else 'PUBLISH')}.get(state)


def _repair_ids(record):
    check_repair = _check_repair_id(record)
    found = [] if check_repair is None else [check_repair]
    claims = record.get('review_repair_claims')
    if type(claims) is not list:
        return found
    for claim in claims:
        if type(claim) is dict:
            repair_id = claim.get('repair_task_id')
            if (type(repair_id) is str and _HEX32.fullmatch(repair_id) and
                    repair_id not in found):
                found.append(repair_id)
    return found


def _since(record, developer, step):
    """The recorded start time of the present step, or None when absent."""
    if step == STEP_QUEUED:
        return _text(record.get('created_at')) or None
    if step == 'DEVELOPER_RUNNING':
        if developer is None:
            return None
        return _text(developer.get('created_at')) or None
    if step == 'RUN_REMOTE_TEST':
        published = record.get('published_pr')
        if type(published) is not dict:
            return None
        return _text(published.get('recorded_at')) or None
    return None


def _card_base(task_id, record, column, step):
    developer = record.get('developer')
    developer = developer if type(developer) is dict else None
    return {
        'id': task_id,
        'title': _title(record),
        'column': column,
        'step': step,
        'since': _since(record, developer, step),
        'updated_at': _text(record.get('updated_at')),
        'developer': _text(developer.get('provider_profile')) if developer else None,
        'model': _text(developer.get('model')) if developer else None,
        'project': _text(record.get('project_id')),
        'pr': _pr_number(record),
        'note': NOTES.get(step),
    }


def _unreadable_entry(task_id, key):
    return {
        'key': key,
        'repair_keys': {},
        'repair_ids': [],
        'continues': None,
        'card': {
            'id': task_id,
            'title': None,
            'column': 'attention',
            'step': STEP_RECORD_UNREADABLE,
            'since': None,
            'updated_at': None,
            'developer': None,
            'model': None,
            'project': None,
            'pr': None,
            'note': NOTES.get(STEP_RECORD_UNREADABLE),
        },
    }


def _read_record(store, directory, task_id):
    try:
        return store._read_at(directory, task_id, validate=False)
    except Exception:
        return store._read_raw_at(directory, task_id)[0]


def _list_task_ids(store):
    lister = getattr(store, '_all_task_ids', None)
    if callable(lister):
        return lister()
    return store.task_ids()


def _cached_entry(store, root_key, task_id, key):
    if root_key is None:
        return None
    cached = _CACHE.get((root_key, task_id))
    if cached is None or cached['key'] != key:
        return None
    for repair_id, repair_key in cached['repair_keys'].items():
        if record_key(store, repair_id) != repair_key:
            return None
    return cached


def _remember(root_key, task_id, entry):
    if root_key is not None:
        _CACHE[(root_key, task_id)] = entry


def _read_entry(store, directory, root_key, task_id, key):
    if key is None:
        entry = _unreadable_entry(task_id, key)
        _remember(root_key, task_id, entry)
        return entry
    try:
        record = _read_record(store, directory, task_id)
    except Exception:
        record = None
    if type(record) is not dict:
        entry = _unreadable_entry(task_id, key)
        _remember(root_key, task_id, entry)
        return entry
    repair_keys = {}
    repair_ids = _repair_ids(record)
    for repair_id in repair_ids:
        repair_keys[repair_id] = record_key(store, repair_id)
    child_records = {}

    def read_child(child_id):
        if type(child_id) is not str or _HEX32.fullmatch(child_id) is None:
            raise ValueError('repair Task ID is not readable')
        if child_id not in repair_keys:
            repair_keys[child_id] = record_key(store, child_id)
        if child_id not in child_records:
            child_records[child_id] = _read_record(store, directory, child_id)
        return child_records[child_id]

    if _is_finished(record):
        column, step = 'done', STEP_DONE
    else:
        developer = record.get('developer')
        if developer is None:
            column, step = 'queued', STEP_QUEUED
        elif type(developer) is not dict:
            column, step = 'attention', STEP_RECORD_UNREADABLE
        else:
            try:
                step = (_check_repair_step(record, read_child) or
                        task_step(record, read_child))
            except Exception:
                step = STEP_RECORD_UNREADABLE
            if type(step) is not str or not step:
                step = STEP_RECORD_UNREADABLE
            column = STEP_COLUMNS.get(step, 'attention')
    entry = {
        'key': key,
        'repair_keys': repair_keys,
        'repair_ids': repair_ids,
        'continues': idle_route_reminder._continues(record),
        'card': _card_base(task_id, record, column, step),
    }
    _remember(root_key, task_id, entry)
    return entry


def build_board(store=None):
    """Build the read-only board document from ``store``."""
    with _CACHE_LOCK:
        now = _utc_now()
        generated_at = now.strftime(_UTC_SECONDS)
        if store is None:
            from .task_store import TaskStore
            store = TaskStore()
        root = getattr(store, 'root', None)
        root_key = str(root) if root is not None else None
        try:
            task_ids = _list_task_ids(store)
        except Exception:
            return _document(generated_at, PROBLEM_STORE_UNREADABLE, [])
        if root_key is not None:
            current = set(task_ids)
            for cache_key in list(_CACHE):
                if cache_key[0] == root_key and cache_key[1] not in current:
                    del _CACHE[cache_key]
        cutoff_ns = int((now - timedelta(days=WINDOW_DAYS)).timestamp() * 1_000_000_000)
        candidates = []
        for task_id in task_ids:
            key = record_key(store, task_id)
            if key is None:
                candidates.append((0, task_id, None))
                continue
            mtime_ns = key[3] if len(key) > 3 and type(key[3]) is int else 0
            if mtime_ns >= cutoff_ns:
                candidates.append((mtime_ns, task_id, key))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        candidates = candidates[:MAX_CARDS]
        entries = []
        directory = None
        try:
            for _mtime_ns, task_id, key in candidates:
                entry = _cached_entry(store, root_key, task_id, key)
                if entry is None:
                    if directory is None:
                        directory = store._dirfd(create=False)
                        if directory is None:
                            return _document(generated_at, PROBLEM_STORE_UNREADABLE, [])
                    entry = _read_entry(store, directory, root_key, task_id, key)
                entries.append(entry)
        finally:
            if directory is not None:
                os.close(directory)
        candidate_ids = {entry['card']['id'] for entry in entries}
        named_repair_ids = set()
        continued_ids = set()
        for entry in entries:
            named_repair_ids.update(entry['repair_ids'])
            if entry.get('continues') is not None:
                continued_ids.add(entry['continues'])
        hidden_ids = candidate_ids & named_repair_ids
        cards = []
        for entry in entries:
            card = dict(entry['card'])
            if card['id'] in hidden_ids or card['id'] in continued_ids:
                continue
            card['repairs'] = sum(
                1 for repair_id in entry['repair_ids'] if repair_id in candidate_ids)
            cards.append(card)
        return _document(generated_at, None, cards)
