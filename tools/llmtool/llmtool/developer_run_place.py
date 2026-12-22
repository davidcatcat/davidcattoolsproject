"""Where a Developer run went: the Mac or a named host (#3963).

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

A Codex, AGY or home LLM (gw-agent) run always goes to the user's own machine,
so its record has only the first form, and only once the provider's program was
started (``local``).

This module imports nothing from the package and never raises from its
builders: a value it cannot place gives ``None`` (no field).
"""

from __future__ import annotations

from collections.abc import Mapping
import re
import sys
from typing import Any

FIELD = 'run_place'
WHERE_MAC = 'MAC'
WHERE_HOST = 'HOST'
# The store's fixed refusal code for the field in any other form.
RUN_PLACE_INVALID = 'DEVELOPER_RUN_PLACE_INVALID'
# The provider profiles whose records may carry the field in any form.
PROFILES = frozenset(('claude', 'opencode'))
# The provider profiles that always run on the user's own machine: their
# records may carry the field only in the local form (``mac``).
LOCAL_PROFILES = frozenset(('codex', 'agy', 'gw-agent'))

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


def allowed(profile: Any, value: Any) -> bool:
    """True when a record of ``profile`` may carry ``value`` as the field."""
    if profile in LOCAL_PROFILES:
        return valid(value) and value['where'] == WHERE_MAC
    return profile in PROFILES and valid(value)


def local(error: Any = None, *, started: bool = False) -> dict[str, str] | None:
    """The field for the end of one Codex, AGY or home LLM run.

    ``started`` is True once the route reported its started program (its launch
    callback) or returned a result. Otherwise only a process fact that
    ``error`` carries shows a start: ``attempted`` (the Codex adapter sets it
    from the process it holds) or an observed exit status. The error's code is
    never read. ``None`` when nothing shows that the program was started. Never
    raises.
    """
    try:
        if started is True or getattr(error, 'attempted', None) is True:
            return mac()
        for name in ('execution_facts', '_llmtool_direct_codex_execution'):
            facts = getattr(error, name, None)
            if isinstance(facts, Mapping) and type(facts.get('process_exit_code')) is int:
                return mac()
    except Exception:
        pass
    return None


class AttemptCounter:
    """Count the attempts of one OpenCode run call.

    ``opencode_direct_developer.run`` calls its ``prelaunch_validate`` first in
    each named host's attempt, in order, and once more in the Mac run. Wrapping
    that check counts the attempts begun, so the last one is known: 1 to n for
    the n named hosts, n + 1 for the Mac. The check runs before the launch
    boundary (security v93 F1): a count only says which attempt an outcome
    belongs to, never that the attempt reached its host or the Mac.

    Each call also keeps the frame that made it: a named host's attempt runs in
    its own call, and an error that attempt raised carries that call's frame in
    its traceback, even when the run call raises it again later (the first
    full host's refusal, raised after every host was tried). ``raised_in``
    names that attempt. The frames are held only in memory, for this one run
    call, and never stored.
    """

    def __init__(self) -> None:
        self.count = 0
        self._callers: list[Any] = []

    def wrap(self, check):
        def counted():
            self.count += 1
            try:
                caller = sys._getframe(1)
            except Exception:
                caller = None
            self._callers.append(caller)
            return check()
        return counted

    def raised_in(self, error: Any, hosts: Any) -> int | None:
        """The 1-based named host attempt whose own call raised ``error``.

        Only the first ``hosts`` attempts (the named hosts) are matched. None
        when no attempt, or more than one, matches, or when the attempts'
        calls are not all distinct from each other and from the Mac run's.
        Never raises.
        """
        try:
            if type(hosts) is not int or hosts < 1:
                return None
            callers = self._callers[:hosts]
            if not callers or any(caller is None for caller in callers):
                return None
            if len({id(caller) for caller in callers}) != len(callers):
                return None
            if any(other is caller for other in self._callers[hosts:]
                   for caller in callers):
                return None
            frames = []
            trace = getattr(error, '__traceback__', None)
            while trace is not None and len(frames) < 4096:
                frames.append(trace.tb_frame)
                trace = trace.tb_next
            matches = [attempt for attempt, caller in enumerate(callers, 1)
                       if any(frame is caller for frame in frames)]
            return matches[0] if len(matches) == 1 else None
        except Exception:
            return None


def opencode(outcome: Any, entries: Any, attempts: Any,
             raised_in: Any = None, *, returned: bool = False,
             mac_launched: bool = False) -> dict[str, Any] | None:
    """The field for one OpenCode run call's result or error.

    ``entries`` are the named host entries in order (empty for the Mac route),
    ``attempts`` the AttemptCounter count and ``raised_in`` its ``raised_in``
    answer for an error (None when not known). ``returned`` is True when
    ``outcome`` is the result the run call returned; ``mac_launched`` is True
    once the adapter reported the Mac process it started (its launch callback).

    An attempt begins at the launch boundary and nowhere earlier (security
    v93 F1): on the Mac when the provider process is started, on a named host
    when the remote run is called for it. Every check before that boundary
    (validation before launch, D6, dispatch, spawn authorization, source and
    scope checks) is no attempt, and a refusal or error there gives no field,
    whatever frames its traceback shows. The place is taken only from a fact
    recorded at the boundary:

    * a named host: the outcome's own host name, or the remote run's own
      ``launch_state`` on it (only the remote run's result sets it). The
      host is the one named, else the attempt whose own call raised it
      (``raised_in``: the first full host after every host was tried), else
      the last attempt counted, except a full host's refusal when several
      hosts were named and which one is not known (no field);
    * the Mac: a returned result without a host, the launch callback, or an
      adapter error that says its Mac process started (``attempted`` with no
      ``launch_state``).

    ``attempts`` and ``raised_in`` only say which named host; they never show
    that a boundary was reached. Never raises.
    """
    try:
        entries = tuple(entries or ())
        if entries:
            name = getattr(outcome, 'executed_host', None)
            if type(name) is str:
                return host_named(entries, name)
            if type(getattr(outcome, 'launch_state', None)) is str:
                # The remote run's own result for one named host's attempt.
                count = attempts if type(attempts) is int else 0
                if (type(raised_in) is int and 1 <= raised_in <= len(entries) and
                        raised_in <= count):
                    return host(entries, raised_in - 1)
                if (len(entries) > 1 and
                        getattr(outcome, 'direct_opencode_code', None) in _NO_FREE_PLACE_CODES):
                    return None
                if 1 <= count <= len(entries):
                    return host(entries, count - 1)
                return None
        if returned is True or mac_launched is True:
            # A result made on the Mac, or a Mac process the adapter reported.
            return mac()
        if (isinstance(outcome, BaseException) and
                getattr(outcome, 'launch_state', None) is None and
                getattr(outcome, 'attempted', None) is True):
            # The adapter's own error for a Mac process that started.
            return mac()
        return None
    except Exception:
        return None
