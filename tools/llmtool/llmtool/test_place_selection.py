"""Checked exact-head choices and the unconfigured default."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
import hashlib
from pathlib import Path

from .errors import LLMToolError

from . import selfdev_test_backend as backend, settings_migration as migration, task_store


SettingsFilesRetired = migration.SettingsFilesRetired


@dataclass
class Selection:
    names: tuple
    kind: str
    aliases: dict
    hosts: dict = field(repr=False)

    def canonical(self, name):
        return self.aliases.get(name, name)

    def host(self, name=None):
        name = self.names[0] if name is None else name
        if type(name) is not str or self.canonical(name) not in self.hosts:
            raise KeyError
        name = self.canonical(name)
        return name, self.hosts[name]

    def next_host(self, task, executor, sha):
        """Use the next listed SSH place only on an already authorized repeat."""
        attempted = set()
        for group, key in (('remote_test_outcomes', 'sha'),
                           ('remote_test_receipts', 'source_sha')):
            for item in task.get(group) or ():
                if (type(item) is dict and item.get('executor_task') == executor and
                        item.get(key) == sha and
                        (item.get('result') == 'TIMEOUT' or
                         (item.get('result') == 'UNAVAILABLE' and
                          item.get('code') in ('SSH_FAILED', 'SSH_UNAVAILABLE')))):
                    attempted.add(self.canonical(item.get('host')))
        first = self.names[0]
        if first in attempted:
            return next((name for name in self.hosts if name not in attempted), first)
        return first


_snapshot = ContextVar('exact_head_selection', default=None)
_directory = ContextVar('test_settings_directory', default=None)


@contextmanager
def pinned(choice):
    """Keep advance and its synchronous CLI adapter on one checked pair."""
    saved = _snapshot.set(choice)
    try:
        yield
    finally:
        _snapshot.reset(saved)


def with_directory(run):
    """Record checks during an injected run use that run's history directory."""
    @wraps(run)
    def wrapped(*args, **kwargs):
        path = kwargs.get('config_path')
        if not path:
            return run(*args, **kwargs)
        saved = _directory.set(Path(path).absolute().parent)
        try:
            return run(*args, **kwargs)
        finally:
            _directory.reset(saved)
    return wrapped


def check_unpaired():
    """Check only retirement before planning a retry. Full validation stays in read."""
    if _snapshot.get() is None:
        try:
            migration.paired(backend.default_config_path().absolute().parent)
        except OSError:
            # The normal reader handles an inaccessible directory.
            pass


def read(path=None):
    """None means both new files were absent. All other failures are terminal."""
    try:
        if path is None and _snapshot.get() is not None:
            return _snapshot.get()
        root = (backend.default_config_path() if path is None else Path(path)).absolute().parent
        view = migration.read_new_settings(root, optional=True)
        if view is None:
            return None
        names = view.setting.tests.exact_head
        if not names:
            raise ValueError
        hosts = {}
        keys = task_store.REMOTE_TEST_HOST_KEYS | set(task_store.REMOTE_TEST_HOST_OPTIONS)
        for name in names:
            place = view.places[name]
            if place['kind'] == 'ssh':
                entry = {k: place[k] for k in keys if place.get(k) is not None}
                task_store.check_remote_test_host(entry, task_store.REMOTE_TEST_HOST_KEYS)
                hosts[name] = entry
            elif place['kind'] == 'ci' and place['workflow'] != migration.WORKFLOW:
                raise ValueError
        kind = {'ssh': backend.BACKEND_SSH, 'ci': backend.BACKEND_CI,
                'local': backend.BACKEND_LOCAL}[view.places[names[0]]['kind']]
        return Selection(names, kind, view.aliases, hosts)
    except SettingsFilesRetired:
        raise
    except Exception:
        raise backend.SelfdevTestBackendError() from None


def recorded_kind(name):
    """A bare SSH alias can look like an id. Trust only bound catalogue names."""
    if type(name) is not str:
        return None
    try:
        root = _directory.get() or backend.default_config_path().parent
        return migration.recorded_place_kind(root, name)
    except Exception:
        return None


def place_history_path():
    """#4380: the place history file ``recorded_kind`` would read now.

    The same folder rule as ``recorded_kind``: an injected run's history
    folder, else the default user settings folder. Reads no file.
    """
    root = _directory.get() or backend.default_config_path().parent
    return Path(root) / migration.catalogue.PLACE_HISTORY_NAME


def display(name):
    """Translate historical aliases for messages without modifying signed data."""
    if not task_store._valid_host_name(name):
        return name
    try:
        choice = read()
    except SettingsFilesRetired:
        raise
    except backend.SelfdevTestBackendError:
        return name
    return choice.canonical(name) if choice else name


class NamedStore:
    """Bind the checked local or hosted id before persistence and event delivery."""

    def __init__(self, store, name):
        self.store = store
        self.name = name

    def __getattr__(self, attr):
        return getattr(self.store, attr)

    def append_remote_test_receipt(self, task_id, receipt):
        named = dict(receipt)
        digest = named.pop('receipt_digest', None)
        if digest != hashlib.sha256(task_store._json_bytes(named)).hexdigest():
            raise LLMToolError('REMOTE_TEST_RECEIPT_INVALID')
        named['host'] = self.name
        named['receipt_digest'] = hashlib.sha256(task_store._json_bytes(named)).hexdigest()
        return self.store.append_remote_test_receipt(task_id, named)
