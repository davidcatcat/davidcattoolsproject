"""TreeGuard answer classification (Issue #3989).

llmtool runs TreeGuard as a command. TreeGuard answers with one line
holding exactly one JSON object and an exit status. This pure module
is given that line and that status and says one of three things:

* ``done`` -- the object's ``kind`` is ``"ok"`` and the status is 0;
* ``refused`` -- the object's ``kind`` is ``"refused"`` and the status
  is 1;
* ``not_trusted`` -- everything else: a missing line, a malformed
  line, or a kind that does not match the status.

A done or refused answer carries the object's ``code`` and its other
fields: every field of the object except ``kind`` and ``code``. A not
trusted answer carries neither. This module is pure: it runs no
command, reads no file and touches no network.
"""

import json
from collections import namedtuple

DONE = 'done'
REFUSED = 'refused'
NOT_TRUSTED = 'not_trusted'

KIND_OK = 'ok'
KIND_REFUSED = 'refused'
STATUS_DONE = 0
STATUS_REFUSED = 1

# One result for all three verdicts:
#   Result(verdict, code, fields, reason)
# ``fields`` holds every field of the answer object except ``kind`` and
# ``code``; ``reason`` is a short string only when the verdict is
# ``not_trusted``.
Result = namedtuple('Result', ('verdict', 'code', 'fields', 'reason'))


def _not_trusted(reason):
    return Result(NOT_TRUSTED, None, {}, reason)


def _trusted(verdict, data):
    code = data.get('code')
    fields = {key: value for key, value in data.items()
              if key not in ('kind', 'code')}
    return Result(verdict, code, fields, None)


def classify(line, status):
    """Classify one TreeGuard answer.

    ``line`` is the answer's single line, or ``None`` when the answer
    has no line; ``status`` is the command's exit status. Returns a
    ``Result``; see the module docstring for the three verdicts.
    """
    if isinstance(status, bool) or not isinstance(status, int):
        return _not_trusted('bad status')
    if not isinstance(line, str) or not line.strip():
        return _not_trusted('missing line')
    try:
        data = json.loads(line)
    except ValueError:
        return _not_trusted('malformed line')
    if not isinstance(data, dict):
        return _not_trusted('malformed line')
    kind = data.get('kind')
    if kind == KIND_OK and status == STATUS_DONE:
        return _trusted(DONE, data)
    if kind == KIND_REFUSED and status == STATUS_REFUSED:
        return _trusted(REFUSED, data)
    if kind in (KIND_OK, KIND_REFUSED):
        return _not_trusted('kind and status do not match')
    return _not_trusted('unrecognized kind')
