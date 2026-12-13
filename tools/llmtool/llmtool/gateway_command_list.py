"""Command evidence items for a gateway result's ``commands`` value.

Small, self-contained module: it uses no other llmtool module. The
values owned by the shared command evidence helper are supplied by the
caller, not written here:

* ``limit``  -- the bound on how many items are kept;
* ``render`` -- the rule that turns a command string into the text
  that is kept or withheld;
* ``end``    -- the end value that says no result is known.

The gateway's ``commands`` list carries the command strings only, so
every item gets the supplied ``end`` value. Nothing calls this module
yet; the gateway route is wired to it, with the shared helper's
values, in a later item.
"""

__all__ = ('INVALID_COMMANDS', 'CommandListError', 'command_evidence_items')

# The fixed code on every refusal this module raises.
INVALID_COMMANDS = 'gateway_command_list.invalid'


class CommandListError(ValueError):
    """Refusal of an invalid parameter or ``commands`` value.

    ``code`` is always :data:`INVALID_COMMANDS`. Nothing of a refused
    value is kept: no item list is ever returned alongside it.
    """

    def __init__(self, message):
        super().__init__(message)
        self.code = INVALID_COMMANDS


def command_evidence_items(commands, limit, render, end):
    """Build the command evidence items for a gateway ``commands`` value.

    ``commands`` is the value found under the ``commands`` key of a
    gateway result; ``None`` means the value is absent and gives an
    empty list. ``limit`` is the bound on how many items are kept (a
    positive whole number, ``int``; a bool is not one), ``render`` the
    rule that turns a command string into the kept or withheld text,
    and ``end`` the end value that says no result is known.

    Returns one item per command string, in the gateway's order, up to
    ``limit``. Each item is a dict ``{'command': kept_text,
    'end': end}`` where ``kept_text`` is what ``render`` returns for
    the command string; every item gets the supplied ``end`` value
    because the gateway's list carries the command strings only.

    Raises :class:`CommandListError` (code :data:`INVALID_COMMANDS`)
    when ``limit`` is not a positive whole number, ``render`` is not
    callable, or ``commands`` is not a list of strings; no item of a
    refused value is kept.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise CommandListError(
            'limit must be a positive whole number')
    if not callable(render):
        raise CommandListError('render must be callable')
    if commands is None:
        return []
    if not isinstance(commands, list):
        raise CommandListError(
            'commands must be a list of command strings')
    for command in commands:
        if not isinstance(command, str):
            raise CommandListError(
                'commands must be a list of command strings')
    return [{'command': render(command), 'end': end}
            for command in commands[:limit]]
