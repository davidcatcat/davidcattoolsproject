"""Where a Claude or OpenCode Developer run went: the Mac or a named host (#3963).

The Developer record keeps it as ``developer.run_place``, a field of its own,
in exactly one of three forms:

* ``{'where': 'MAC'}``: the run went to the Mac;
* ``{'where': 'HOST', 'alias': <alias>}``: the run went to a named remote host
  whose entry uses the user's SSH settings (``"ssh_config": true``), and the
  entry's host value is a plain SSH alias, which is only a label;
* ``{'where': 'HOST', 'position': <n>}``: the run went to the named remote
  host at position ``n`` (1 is the first) in the route setting, for every
  other entry.

Advisor ruling: never an address, a user name or a path, whatever the entry
holds. An alias is therefore only a short label of letters, digits, ``-`` and
``_`` that starts with a letter: it has no ``.`` or ``:`` (so no IPv4 or IPv6
address and no DNS name), no ``@`` and no ``/``. An entry whose host value is
anything else, or equals the entry's user name, gives its position.

This module imports nothing from the package and never raises from its
builders: a value it cannot place gives ``None`` (no field).
"""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

FIELD = 'run_place'
WHERE_MAC = 'MAC'
WHERE_HOST = 'HOST'
# The store's fixed refusal code for the field in any other form.
RUN_PLACE_INVALID = 'DEVELOPER_RUN_PLACE_INVALID'
# The provider profiles whose records may carry the field.
PROFILES = frozenset(('claude', 'opencode'))

MAX_POSITION = 1024
_ALIAS = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,62}\Z')

# The OpenCode adapter's own codes for a host with no free place
# (opencode_direct_developer._REMOTE_NO_FREE_PLACE_CODES).
_NO_FREE_PLACE_CODES = frozenset(('REMOTE_HOST_BUSY', 'REMOTE_HOST_HELD'))


def mac() -> dict[str, str]:
    """The field for a run that went to the Mac."""
    return {'where': WHERE_MAC}


def _alias(entry: Mapping[str, Any]) -> str | None:
    if entry.get('ssh_config') is not True:
        return None
    host = entry.get('host')
    if type(host) is not str or _ALIAS.match(host) is None:
        return None
    user = entry.get('user')
    if type(user) is str and host.casefold() == user.casefold():
        return None
    return host


def host(entries: Any, index: Any) -> dict[str, Any] | None:
    """The field for the entry at 0-based ``index`` of the setting's ``entries``.

    The alias when the entry uses the user's SSH settings and its host value
    is a plain alias, else the entry's 1-based position. ``None`` when the
    index names no entry.
    """
    try:
        if (type(index) is not int or index < 0 or index >= MAX_POSITION or
                index >= len(entries)):
            return None
        entry = entries[index]
        if not isinstance(entry, Mapping):
            return None
        alias = _alias(entry)
    except Exception:
        return None
    if alias is not None:
        return {'where': WHERE_HOST, 'alias': alias}
    return {'where': WHERE_HOST, 'position': index + 1}


def host_named(entries: Any, name: Any) -> dict[str, Any] | None:
    """The field for the entry whose host value is ``name`` (case folded).

    The route setting refuses a host named twice under the same case-folded
    name, so at most one entry matches. ``None`` when none does.
    """
    if type(name) is not str:
        return None
    try:
        for index, entry in enumerate(entries):
            value = entry.get('host') if isinstance(entry, Mapping) else None
            if type(value) is str and value.casefold() == name.casefold():
                return host(entries, index)
    except Exception:
        return None
    return None


def valid(value: Any) -> bool:
    """True only for the field in exactly one of its three forms."""
    if type(value) is not dict:
        return False
    if set(value) == {'where'}:
        return value['where'] == WHERE_MAC and type(value['where']) is str
    if value.get('where') != WHERE_HOST or type(value.get('where')) is not str:
        return False
    if set(value) == {'where', 'alias'}:
        alias = value['alias']
        return type(alias) is str and _ALIAS.match(alias) is not None
    if set(value) == {'where', 'position'}:
        position = value['position']
        return type(position) is int and 1 <= position <= MAX_POSITION
    return False


class AttemptCounter:
    """Count the attempts of one OpenCode run call.

    ``opencode_direct_developer.run`` calls its ``prelaunch_validate`` first in
    each named host's attempt, in order, and once more in the Mac run. Wrapping
    that check counts the attempts made, so the last one is known: 1 to n for
    the n named hosts, n + 1 for the Mac.
    """

    def __init__(self) -> None:
        self.count = 0

    def wrap(self, check):
        def counted():
            self.count += 1
            return check()
        return counted


def opencode(outcome: Any, entries: Any, attempts: Any) -> dict[str, Any] | None:
    """The field for one OpenCode run call's result or error.

    ``entries`` are the named host entries in order (empty for the Mac route,
    which always gives the Mac) and ``attempts`` the AttemptCounter count.
    The caller asks only once the run call was made. The result's or the error's own
    host name decides first; a result made on the Mac, or an error of a
    process started on the Mac, is the Mac. A remote refusal that started
    nothing names the host of the last attempt; when several hosts were named
    and the refusal is the first full host's, raised after every host was
    tried, which host that was is not known and no field is given. A refusal
    before any process or connection names the attempt it ended, only when
    that cannot be the Mac run's own refusal. Never raises.
    """
    try:
        entries = tuple(entries or ())
        if not entries:
            # The Mac route: every run of the call went to the Mac.
            return mac()
        if type(attempts) is not int or attempts < 0:
            return None
        name = getattr(outcome, 'executed_host', None)
        if type(name) is str:
            return host_named(entries, name)
        executed_on = getattr(outcome, 'executed_on', None)
        launch_state = getattr(outcome, 'launch_state', None)
        if launch_state is not None:
            # The remote run's own refusal: nothing started on that host.
            if (len(entries) > 1 and
                    getattr(outcome, 'direct_opencode_code', None) in _NO_FREE_PLACE_CODES):
                return None
            if 1 <= attempts <= len(entries):
                return host(entries, attempts - 1)
            return None
        if executed_on == 'HOST':
            return None
        if executed_on == 'MAC' or getattr(outcome, 'attempted', None) is True:
            # A result made on the Mac, or a Mac process that started.
            return mac() if attempts == len(entries) + 1 else None
        # Nothing started anywhere. Only a count that cannot be the Mac run's
        # own refusal names a host.
        if 1 <= attempts < len(entries):
            return host(entries, attempts - 1)
        if attempts == len(entries) + 1:
            return mac()
        return None
    except Exception:
        return None
