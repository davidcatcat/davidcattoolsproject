"""Hold new Developer dispatches while this machine's load is high.

Owner rule (2026-12-07, PM-relayed; hold figure changed to 50 by the Owner
2026-12-08, #289 c7506521945,
https://github.com/davidcatcat/davidcattoolsproject/issues/289#issuecomment-7506521945):
when the 1-minute load average (the leftmost load figure) reads 50 or more, no
new dispatch starts; new dispatches start again only after it reads below 20.
Between the two figures the state stays as it was. Only the Owner changes the
two figures.

Scope: the ``task delegate`` CLI entry only. Repairs, drives, advances, reviews
and merges are not held. A held call is refused before any Task or D6 write, so
it uses no start allowance and can simply be run again.

The held state is one small file beside the Task store directory, shared by
every process of this user. It exists only while dispatches are held. A state
file that cannot be read counts as not held, and a load figure that cannot be
read never refuses a call.
"""

import os
from pathlib import Path

__all__ = (
    'HOLD_AT', 'RELEASE_BELOW', 'REFUSAL', 'STATE_NAME',
    'decide', 'refusal', 'state_path',
)

HOLD_AT = 50.0
RELEASE_BELOW = 20.0
REFUSAL = 'DISPATCH_LOAD_HOLD'
STATE_NAME = 'load-hold.state'
_HELD = 'HOLD'


def decide(held, load):
    """Return whether dispatches are held after reading ``load``."""
    if held:
        return not load < RELEASE_BELOW
    return load >= HOLD_AT


def state_path(store):
    """The state file for ``store``, or None when the store has no location."""
    root = getattr(store, 'root', None)
    if root is None:
        return None
    try:
        path = Path(root)
    except TypeError:
        return None
    if not path.is_absolute():
        return None
    return path.parent / STATE_NAME


def _read_load():
    try:
        return float(os.getloadavg()[0])
    except (AttributeError, OSError, TypeError, ValueError, IndexError):
        return None


def _is_held(path):
    if path is None:
        return False
    try:
        with open(path, 'r', encoding='ascii') as handle:
            return handle.read(16).strip() == _HELD
    except (OSError, UnicodeError, ValueError):
        return False


def _record(path, held):
    """Write or remove the state file; a failure never stops the caller."""
    if path is None:
        return
    if not held:
        try:
            os.unlink(path)
        except OSError:
            pass
        return
    temporary = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (_HELD + '\n').encode('ascii'))
        finally:
            os.close(fd)
        os.replace(temporary, path)
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass


def refusal(store, *, load=None):
    """Return the refusal text while new dispatches are held, else None.

    ``load`` is the 1-minute load average; when omitted it is read from the
    system. The held state is updated when this reading begins or ends a hold.
    """
    if load is None:
        load = _read_load()
    if load is None:
        return None
    path = state_path(store)
    was_held = _is_held(path)
    held = decide(was_held, load)
    if held != was_held:
        _record(path, held)
    if not held:
        return None
    return (f'{REFUSAL}: the 1-minute load is {load:.2f}; new dispatches are held '
            f'from {HOLD_AT:g} until the load reads below {RELEASE_BELOW:g}; '
            'no Task or D6 write was made. Next step: run the same command again '
            f'when the load is below {RELEASE_BELOW:g}.')
