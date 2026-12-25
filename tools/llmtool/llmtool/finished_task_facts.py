"""#5086: what the inbox scans learned from the Task records, kept between processes.

``task inbox`` scans every stored record three times: the listing
(``TaskStore.task_ids``), the scan for ended Tasks
(``active_pm_inbox._terminal_scan``) and the route scan
(``idle_route_reminder._scan_pass``). Each keeps its short answers in the
TaskStore object. This module carries those answers to the next process in one
small file, so a record that did not change is not read again for them.

Kept, per Task ID and record file key (``task_index.record_key``):

- ``listed``: the answer of the listing, for every readable record;
- ``ended``: the summary of the scan for ended Tasks, for a finished Task only;
- ``route``: the summary of the route scan, for a finished Task, or for a Task
  of another project.

Finished is what ``idle_route_reminder._is_finished`` accepts. Everything else
about an unfinished Task is judged new in each process. An answer holds only
IDs, digests, fixed codes, time stamps and flags; one that is anything else
(for example a code that is not a short word) is not kept.

The file is used only when it is whole, private to this user and made for the
same project selection by the same program files (every ``*.py`` of the package,
subfolders included). In any doubt it is ignored and the records are read. A
kept answer only fills the memory of the scans, which compare the file key of
the record before every use, so a changed record is always read.

Like the status index (``task_index``) the file lies beside the store folder,
has a size limit and is replaced in one step. ``fill`` and ``keep`` never raise:
a failed read or write only costs the saving. Only
``active_pm_inbox.read_inbox`` calls them; peek and observe write nothing.
"""

import hashlib
import json
import os
import re
import stat
import uuid

from . import idle_route_reminder, validated_read_digest
from .task_index import _index_path, record_key
from .task_store import TaskStore

FILE_NAME = 'finished-task-facts.dat'
MAX_BYTES = 16 * 1024 * 1024
_SCHEMA_VERSION = 1
_PACKAGE_ROOT = os.path.dirname(os.path.abspath(__file__))
_STATE = '_finished_task_facts'
_LISTED = '_listed_records'
# The methods the three scans read the store with. A store that replaced one of
# them does not answer from the record files alone, so nothing is used or kept.
_READS = ('task_ids', '_all_task_ids', '_dirfd', '_listing_key_at', '_matches_project',
          '_project_selection', '_read_at', '_read_raw_at')
_HEX32 = re.compile(r'[0-9a-f]{32}')
_HEX64 = re.compile(r'[0-9a-f]{64}')
_WORD = re.compile(r'[A-Za-z0-9_.:-]{1,128}')
_ROUTE_KEYS = frozenset(('other', 'held', 'gw_agent', 'runs', 'age', 'continues'))
_GW_AGENT_KEYS = frozenset(idle_route_reminder._GW_AGENT_FACTS) | {'provider_profile'}


def _check(condition):
    if not condition:
        raise ValueError('not a kept answer')


def _text(value, pattern):
    """``value`` when it is None or a text of ``pattern``; raises otherwise."""
    _check(value is None or (type(value) is str and pattern.fullmatch(value) is not None))
    return value


def _route(value):
    _check(type(value) is str and value in idle_route_reminder.DEVELOPER_ROUTES)
    return value


def _pairs(value):
    _check(type(value) is list and
           all(type(item) is list and len(item) == 2 for item in value))
    return value


def _ended_from(value):
    """The ``active_pm_inbox._terminal_summary`` answer of one stored value."""
    _check(type(value) is list and len(value) == 3)
    session, continued, repairs = value
    for repair_id, retried in _pairs(repairs):
        _check(repair_id is not None and type(retried) is bool)
        _text(repair_id, _HEX32)
    return (_text(session, _WORD), _text(continued, _HEX32),
            tuple((repair_id, retried) for repair_id, retried in repairs))


def _ended_value(summary):
    session, continued, repairs = summary
    return [session, continued, [list(item) for item in repairs]]


def _route_from(value):
    """(summary, PM need, continued Task, other project) of one stored value, as
    ``idle_route_reminder._scan_pass`` holds them."""
    _check(type(value) is dict and set(value) == _ROUTE_KEYS and type(value['other']) is bool)
    held, facts, age = value['held'], value['gw_agent'], value['age']
    if held is not None:
        _route(held)
    if facts is not None:
        _check(type(facts) is dict and set(facts) == _GW_AGENT_KEYS)
        for item in facts.values():
            _text(item, _WORD)
    runs = tuple((_route(route), _text(identity, _HEX64))
                 for route, identity in _pairs(value['runs']))
    if age is not None:
        _check(type(age) is list and len(age) in (0, 2))
        if age:
            limit = idle_route_reminder._age_limit(
                {'created_at': age[0], 'timeout_seconds': age[1]})
            _check(limit)
            age = limit
        else:
            age = ()
    # Neither a finished Task nor one of another project ever needs the PM, and
    # its answer depends on no repair Task.
    return ((held, facts, runs, age), (None, False, {}),
            _text(value['continues'], _HEX32), value['other'])


def _route_value(summary, continues, other):
    held, facts, runs, age = summary
    if age:
        age = [age[0].strftime(idle_route_reminder._UTC_SECONDS),
               int(age[1].total_seconds()) // 2]
    return {'other': other, 'held': held, 'gw_agent': facts,
            'runs': [list(item) for item in runs],
            'age': None if age is None else list(age), 'continues': continues}


def _kept(make, read, same):
    """The stored value ``make()`` gives, or None unless reading it back is ``same``."""
    try:
        value = make()
        return value if same(read(value)) else None
    except Exception:
        return None


def _entry_from(task_id, value):
    """(file key, listed or None, ended or None, route or None) of one stored entry."""
    _check(_HEX32.fullmatch(task_id) is not None and type(value) is dict and
           'key' in value and set(value) <= {'key', 'listed', 'ended', 'route'})
    key = value['key']
    _check(type(key) is list and len(key) == 5 and all(type(part) is int for part in key))
    _check('listed' not in value or type(value['listed']) is bool)
    return (key, value.get('listed'),
            _ended_from(value['ended']) if 'ended' in value else None,
            _route_from(value['route']) if 'route' in value else None)


def _reads_records(store):
    """True for a TaskStore that reads its records with the store's own methods."""
    kind = type(store)
    return (isinstance(store, TaskStore) and
            not any(name in store.__dict__ or
                    getattr(kind, name) is not getattr(TaskStore, name) for name in _READS))


def _programs():
    """The digest of the program files as they are on disk now, or None in doubt."""
    return validated_read_digest.validator_digest(package_root=_PACKAGE_ROOT)


def _payload(programs, selection, entries):
    body = json.dumps({'schema_version': _SCHEMA_VERSION, 'programs': programs,
                       'selection': list(selection), 'entries': entries},
                      sort_keys=True, separators=(',', ':')).encode('ascii')
    # The first line is the digest of the rest: a damaged file is never read as whole.
    return hashlib.sha256(body).hexdigest().encode('ascii') + b'\n' + body


def _private(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
            stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1 and
            info.st_size <= MAX_BYTES)


def _file_bytes(path):
    """The bytes of a private regular file within the size limit, else None."""
    try:
        if not _private(os.stat(path, follow_symlinks=False)):
            return None
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as stream:
            if not _private(os.fstat(stream.fileno())):
                return None
            raw = stream.read(MAX_BYTES + 1)
    except OSError:
        return None
    return raw if len(raw) <= MAX_BYTES else None


def _load(path, programs, selection):
    """The stored entries, or None when the file may not be used."""
    raw = _file_bytes(path)
    if raw is None:
        return None
    digest, _, body = raw.partition(b'\n')
    if hashlib.sha256(body).hexdigest().encode('ascii') != digest:
        return None
    data = json.loads(body.decode('ascii'))
    if (type(data) is not dict or
            set(data) != {'schema_version', 'programs', 'selection', 'entries'} or
            type(data['schema_version']) is not int or
            data['schema_version'] != _SCHEMA_VERSION or
            data['programs'] != programs or data['selection'] != list(selection) or
            type(data['entries']) is not dict):
        return None
    return data['entries']


def fill(store, ended_memo):
    """Give the scans of ``store`` the answers an earlier process kept.

    ``ended_memo`` names the attribute the scan for ended Tasks keeps its answers
    in. The file is read once per store object and project selection.
    """
    try:
        if not _reads_records(store):
            return
        selection = store._project_selection()
        state = store.__dict__.get(_STATE)
        if state is not None and state['selection'] == selection:
            return
        store.__dict__.pop(_STATE, None)
        place = _index_path(store)
        programs = _programs()
        if place is None or programs is None:
            return
        state = {'path': place.parent / FILE_NAME, 'selection': selection,
                 'programs': programs, 'entries': None}
        store.__dict__[_STATE] = state
        entries = _load(state['path'], programs, selection)
        if entries is None:
            return
        # Every entry is judged before the first one is used.
        found = {task_id: _entry_from(task_id, value) for task_id, value in entries.items()}
        listed = {}
        ended = store.__dict__.setdefault(ended_memo, {})
        routes = store.__dict__.setdefault(
            idle_route_reminder._MEMO, {'records': {}})['records']
        for task_id, (key, shown, summary, route) in found.items():
            if shown is not None:
                listed[task_id] = (key, shown)
            if summary is not None:
                ended.setdefault(task_id, (key, summary, True))
            if route is not None:
                routes.setdefault(task_id, (key,) + route + (True,))
        held = store.__dict__.get(_LISTED)
        if held is not None and held[0] == selection:
            listed.update(held[1])
        store.__dict__[_LISTED] = (selection, listed)
        state['entries'] = entries
    except Exception:
        return


def _collect(store, selection, ended_memo):
    """The entries of the records as they are now, from the memory of the scans."""
    held = store.__dict__.get(_LISTED)
    listed = held[1] if held is not None and held[0] == selection else {}
    ended = store.__dict__.get(ended_memo, {})
    routes = store.__dict__.get(idle_route_reminder._MEMO, {}).get('records', {})
    entries = {}
    for task_id in set(listed) | set(ended) | set(routes):
        # A removed Task has no key; an answer for an older file is left out too.
        key = record_key(store, task_id)
        if key is None:
            continue
        entry = {}
        if task_id in listed and listed[task_id][0] == key:
            entry['listed'] = listed[task_id][1]
        if task_id in ended and ended[task_id][0] == key and ended[task_id][2]:
            summary = ended[task_id][1]
            value = _kept(lambda: _ended_value(summary), _ended_from,
                          lambda found: found == summary)
            if value is not None:
                entry['ended'] = value
        if task_id in routes and routes[task_id][0] == key and routes[task_id][5]:
            _key, view, need, continues, other, _keep = routes[task_id]
            if not need[1] and not need[2]:
                value = _kept(lambda: _route_value(view, continues, other), _route_from,
                              lambda found: (found[0], found[2], found[3]) ==
                              (view, continues, other))
                if value is not None:
                    entry['route'] = value
        if entry:
            entry['key'] = key
            entries[task_id] = entry
    return entries


def _write(path, payload):
    temporary = path.parent / ('.finished-task-facts-' + uuid.uuid4().hex)
    descriptor = None
    try:
        descriptor = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            descriptor = None
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            os.unlink(temporary)
        except OSError:
            pass


def keep(store, ended_memo):
    """Store what the scans of ``store`` know now, if it differs from the file."""
    try:
        state = store.__dict__.get(_STATE)
        if (state is None or not _reads_records(store) or
                store._project_selection() != state['selection']):
            return
        entries = _collect(store, state['selection'], ended_memo)
        if entries == state['entries']:
            return
        # Answers of a program that was replaced meanwhile are not stored as those
        # of the new one, and a folder that is no longer private gets no file.
        if _programs() != state['programs'] or _index_path(store) is None:
            return
        payload = _payload(state['programs'], state['selection'], entries)
        if len(payload) > MAX_BYTES:
            return
        if payload != _file_bytes(state['path']):
            _write(state['path'], payload)
        state['entries'] = entries
    except Exception:
        return
