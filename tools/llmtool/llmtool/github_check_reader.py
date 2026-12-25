"""Read one GitHub exact-head check and its push binding through injected reads.

``github_check_result`` and ``github_run_binding`` are pure: they judge GitHub
objects that somebody else has fetched.  This module is the one reader that
fetches those objects for one repository, one exact commit, one check name, the
trusted app id and the configured workflow path, using a caller-supplied read
function.  It decides nothing itself: the check result comes from
``github_check_result.check_result`` and the binding answer from
``github_run_binding.run_binding``.

Which run decides: one workflow often runs on push and on pull_request, so one
head can have several check runs of the same name.  The reader starts at the
newest check run of the name, head and app and passes over each one whose
binding answer is exactly ``GITHUB_RUN_BINDING_EVENT_NOT_PUSH``.  The newest
check run that is not passed over decides, with its own status and its own
binding answer, whatever a pull_request run or an older run says.  When every
check run is passed over, the answer is the newest one with that refusal, so a
pull_request run alone never counts.

The injected read function is the only source of data.  It receives a request
path and, optionally, the caller's byte bound, and returns either an already
parsed JSON object or the raw JSON text the GitHub API answered with.  Nothing
here performs network, file, Git, ``gh`` or environment access, and no response
text is ever placed in an answer.  The single public entry,
:func:`read_check_result`, never raises.
"""

import json
import re

from .github_check_result import (
    CHECK_RESULT_NOT_RUN,
    CheckResult,
    GITHUB_CHECK_RESULT_INVALID,
    GithubCheckResultError,
    check_result,
)
from .github_run_binding import (
    GITHUB_RUN_BINDING_EVENT_NOT_PUSH,
    GITHUB_RUN_BINDING_INVALID,
    GITHUB_RUN_BINDING_NO_RUN,
    GITHUB_RUN_BOUND,
    REFUSAL_CODES as _RUN_BINDING_REFUSALS,
    run_binding,
)

__all__ = [
    'GITHUB_CHECK_READER_INCOMPLETE',
    'GITHUB_CHECK_READER_INVALID',
    'GITHUB_CHECK_READER_NOT_OBJECT',
    'GITHUB_CHECK_READER_PERMISSION_DENIED',
    'GITHUB_CHECK_READER_RATE_LIMITED',
    'GITHUB_CHECK_READER_READ_FAILED',
    'GITHUB_CHECK_READER_TOO_LARGE',
    'REFUSAL_CODES',
    'read_check_result',
]

# The injected read failed with no usable answer.
GITHUB_CHECK_READER_READ_FAILED = 'GITHUB_CHECK_READER_READ_FAILED'
# The answer is not the expected JSON object, or an expected value is malformed.
GITHUB_CHECK_READER_INVALID = 'GITHUB_CHECK_READER_INVALID'
# The answer is not a JSON object at all (bad JSON, another JSON kind or text).
GITHUB_CHECK_READER_NOT_OBJECT = 'GITHUB_CHECK_READER_NOT_OBJECT'
# The answer is larger than the caller's byte bound.
GITHUB_CHECK_READER_TOO_LARGE = 'GITHUB_CHECK_READER_TOO_LARGE'
# The API answered with a rate-limit response.
GITHUB_CHECK_READER_RATE_LIMITED = 'GITHUB_CHECK_READER_RATE_LIMITED'
# The API answered with a permission or authentication refusal.
GITHUB_CHECK_READER_PERMISSION_DENIED = 'GITHUB_CHECK_READER_PERMISSION_DENIED'
# A listing could not be read completely; no part of it was judged.
GITHUB_CHECK_READER_INCOMPLETE = 'GITHUB_CHECK_READER_INCOMPLETE'

REFUSAL_CODES = frozenset((
    GITHUB_CHECK_READER_READ_FAILED,
    GITHUB_CHECK_READER_INVALID,
    GITHUB_CHECK_READER_NOT_OBJECT,
    GITHUB_CHECK_READER_TOO_LARGE,
    GITHUB_CHECK_READER_RATE_LIMITED,
    GITHUB_CHECK_READER_PERMISSION_DENIED,
    GITHUB_CHECK_READER_INCOMPLETE,
))

# The answer for a result that names no check run.  It is the binding module's
# own no-run code, so the merge gate treats it as not bound.
GITHUB_CHECK_READER_NO_RUN = GITHUB_RUN_BINDING_NO_RUN
GITHUB_CHECK_READER_NO_BINDING = GITHUB_RUN_BINDING_NO_RUN

# Alternative spellings kept as the same fixed values.
GITHUB_CHECK_READER_NOT_JSON = GITHUB_CHECK_READER_NOT_OBJECT
GITHUB_CHECK_READER_BAD_JSON = GITHUB_CHECK_READER_NOT_OBJECT
GITHUB_CHECK_READER_RATE_LIMIT = GITHUB_CHECK_READER_RATE_LIMITED
GITHUB_CHECK_READER_FORBIDDEN = GITHUB_CHECK_READER_PERMISSION_DENIED
GITHUB_CHECK_READER_READ_ERROR = GITHUB_CHECK_READER_READ_FAILED
GITHUB_CHECK_READER_TOO_BIG = GITHUB_CHECK_READER_TOO_LARGE

DEFAULT_MAX_BYTES = 4 * 1024 * 1024
_PAGE_SIZE = 100
_MAX_PAGES = 1000

_REPOSITORY_RE = re.compile(r'[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}\Z')
_WORKFLOW_PATH_RE = re.compile(
    r'\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml\Z')
_SHA_RE = re.compile(r'[0-9a-f]{40}\Z')

_RATE_HINTS = (
    'rate limit', 'rate_limit', 'ratelimit', 'secondary rate',
    'abuse detection', 'too many requests',
)
_PERMISSION_HINTS = (
    'permission', 'forbidden', 'unauthorized', 'bad credentials',
    'requires authentication', 'resource not accessible', 'not accessible',
    'insufficient scope',
)


class CheckRead:
    """The check result and the binding answer for the run that decided it.

    ``result`` is a ``github_check_result.CheckResult`` when a check listing
    was judged, else ``None`` for a reader refusal.  ``binding`` is
    ``GITHUB_RUN_BOUND``, a fixed binding or reader refusal code, or the no-run
    value when the result names no run.
    """

    __slots__ = ('result', 'binding')

    def __init__(self, result, binding):
        self.result = result
        self.binding = binding

    @property
    def status(self):
        return None if self.result is None else self.result.status

    @property
    def run_id(self):
        return None if self.result is None else self.result.run_id

    @property
    def check_run_id(self):
        return self.run_id

    @property
    def check_result(self):
        return self.result

    @property
    def binding_answer(self):
        return self.binding

    @property
    def run_binding(self):
        return self.binding

    @property
    def answer(self):
        return self.binding

    @property
    def code(self):
        return self.binding if self.result is None else None

    def __iter__(self):
        return iter((self.result, self.binding))

    def __len__(self):
        return 2

    def __getitem__(self, key):
        if isinstance(key, str):
            if key == 'result':
                return self.result
            if key == 'binding':
                return self.binding
            if key == 'run_id':
                return self.run_id
            if key == 'status':
                return self.status
            if key in ('answer', 'code', 'check_result', 'binding_answer',
                       'run_binding', 'check_run_id'):
                return getattr(self, key)
            raise KeyError(key)
        return (self.result, self.binding)[key]

    def get(self, key, default=None):
        try:
            return self[key]
        except (KeyError, IndexError):
            return default

    def __eq__(self, other):
        if isinstance(other, CheckRead):
            return (self.result, self.binding) == (other.result, other.binding)
        if isinstance(other, dict):
            return all(self.get(key, _MISSING) == value
                       for key, value in other.items())
        if isinstance(other, (tuple, list)):
            return tuple(self) == tuple(other)
        return NotImplemented

    def __hash__(self):
        return hash((self.result, self.binding))

    def __repr__(self):
        return f'CheckRead(result={self.result!r}, binding={self.binding!r})'


# Names used by callers that describe the same two-value answer differently.
ReadResult = CheckRead
CheckReaderResult = CheckRead
ReaderResult = CheckRead
CheckReadResult = CheckRead
CheckResultRead = CheckRead


class _Refusal(Exception):
    """Internal carrier of one fixed refusal code; never leaves the module."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


_MISSING = object()


def _invalid():
    return _Refusal(GITHUB_CHECK_READER_INVALID)


def _not_object():
    return _Refusal(GITHUB_CHECK_READER_NOT_OBJECT)


def _is_sha(value):
    return type(value) is str and _SHA_RE.fullmatch(value) is not None


def _is_repository(value):
    return (type(value) is str
            and _REPOSITORY_RE.fullmatch(value) is not None
            and '..' not in value.split('/'))


def _is_workflow_path(value):
    return (type(value) is str
            and _WORKFLOW_PATH_RE.fullmatch(value) is not None)


def _workflow_path_without_ref(path):
    """Drop GitHub's trailing ``@ref`` from a workflow-run path.

    GitHub's workflow-run object names both the file and the ref it ran from,
    for example ``.github/workflows/ci.yml@refs/heads/main``.  The configured
    path has no ref suffix and ``run_binding`` compares them exactly, so the
    reader normalises the suffix only when the remainder is a valid configured
    path.  Anything else is left unchanged so the pure judge refuses it.
    """
    head, separator, ref = path.rpartition('@')
    if separator and ref and _is_workflow_path(head):
        return head
    return path


def _without_ref(workflow_listing):
    """Return a listing whose workflow-run paths drop GitHub's ``@ref``."""
    if type(workflow_listing) is not dict:
        return workflow_listing
    runs = workflow_listing.get('workflow_runs')
    if type(runs) is not list:
        return workflow_listing
    normalised = []
    for run in runs:
        if type(run) is dict:
            path = run.get('path')
            if type(path) is str:
                clean = _workflow_path_without_ref(path)
                if clean != path:
                    run = dict(run)
                    run['path'] = clean
        normalised.append(run)
    listing = dict(workflow_listing)
    listing['workflow_runs'] = normalised
    return listing


def _is_check_name(value):
    """Accept a printable name; ``_quote`` keeps it one query value."""
    if type(value) is not str or not value or len(value) > 200:
        return False
    if value != value.strip():
        return False
    for character in value:
        if not character.isprintable():
            return False
    return True


def _is_app_id(value):
    return type(value) is int and value >= 1


def _is_max_bytes(value):
    return type(value) is int and value >= 1


_QUOTE_SAFE = frozenset(
    'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~')


def _quote(value):
    """Percent-encode one validated check name for a request query value."""
    parts = []
    for character in value:
        if character in _QUOTE_SAFE:
            parts.append(character)
            continue
        for byte in character.encode('utf-8'):
            parts.append(f'%{byte:02X}')
    return ''.join(parts)


def _argument(kwargs, names):
    """Pop the first present alias for one logical argument."""
    for name in names:
        if name in kwargs:
            return kwargs.pop(name)
    return _MISSING


def _arguments(args, kwargs):
    """Return the seven logical arguments, accepting the common orderings."""
    remaining = dict(kwargs)
    read = _argument(remaining, ('read', 'read_function', 'reader',
                                 'fetch', 'get'))
    repository = _argument(remaining, ('repository', 'repo'))
    head_sha = _argument(remaining, ('head_sha', 'head', 'commit'))
    check_name = _argument(remaining, ('check_name', 'check', 'name'))
    app_id = _argument(remaining, ('app_id', 'app', 'trusted_app_id'))
    workflow_path = _argument(remaining, ('workflow_path', 'workflow'))
    max_bytes = _argument(remaining, ('max_bytes', 'limit', 'size_bound'))
    if remaining:
        raise _invalid()

    values = [read, repository, head_sha, check_name, app_id, workflow_path,
              max_bytes]
    positional = list(args)
    # The read function may be first or last; either ordering is accepted.
    if positional and callable(positional[0]):
        candidate = positional.pop(0)
        if values[0] is _MISSING:
            values[0] = candidate
        elif values[0] != candidate:
            raise _invalid()
    elif positional and callable(positional[-1]) and values[0] is _MISSING:
        values[0] = positional.pop(-1)
    # The remaining positional values name repository through max_bytes.
    for index in range(1, len(values)):
        if not positional:
            break
        value = positional.pop(0)
        if values[index] is _MISSING:
            values[index] = value
        elif values[index] != value:
            raise _invalid()
    if positional:
        raise _invalid()
    for index, value in enumerate(values):
        if value is _MISSING:
            values[index] = DEFAULT_MAX_BYTES if index == 6 else None

    read, repository, head_sha, check_name, app_id, workflow_path, max_bytes = values
    # Accept the binding module's workflow-before-app ordering too.
    if type(app_id) is str and type(workflow_path) is int:
        app_id, workflow_path = workflow_path, app_id
    if type(check_name) is int and type(app_id) is str:
        check_name, app_id = app_id, check_name
    if (_is_workflow_path(check_name)
            and not _is_workflow_path(workflow_path)):
        check_name, workflow_path = workflow_path, check_name
    return (read, repository, head_sha, check_name, app_id, workflow_path,
            max_bytes)


def _read_arity(read):
    """Return the number of positional values the injected read accepts."""
    target = read
    if getattr(read, '__code__', None) is None:
        call = getattr(read, '__call__', None)
        if getattr(call, '__code__', None) is not None:
            target = call
    code = getattr(target, '__code__', None)
    if code is None:
        return 1
    count = getattr(code, 'co_argcount', 1)
    if getattr(target, '__self__', None) is not None:
        count -= 1
    return count


def _invoke(read, path, max_bytes):
    if _read_arity(read) >= 2:
        return read(path, max_bytes)
    return read(path)


def _safe_text(exc):
    try:
        return str(exc).lower()
    except Exception:
        return ''


def _exception_code(exc):
    """Map an injected-read exception to one fixed code, without its text."""
    status = None
    for attribute in ('status', 'status_code', 'http_status'):
        value = getattr(exc, attribute, None)
        if type(value) is int:
            status = value
            break
    code = getattr(exc, 'code', '')
    if status is None and type(code) is int:
        status = code
    text = _safe_text(exc)
    hint = text + ' ' + (str(code).lower() if type(code) is str else '')
    if status == 429 or any(item in hint for item in _RATE_HINTS):
        return GITHUB_CHECK_READER_RATE_LIMITED
    if status in (401, 403) or any(item in hint for item in _PERMISSION_HINTS):
        return GITHUB_CHECK_READER_PERMISSION_DENIED
    if status is None and '429' in hint:
        return GITHUB_CHECK_READER_RATE_LIMITED
    if status is None and ('401' in hint or '403' in hint):
        return GITHUB_CHECK_READER_PERMISSION_DENIED
    return GITHUB_CHECK_READER_READ_FAILED


def _api_error_code(data):
    """Return a fixed code for a GitHub API error object, else None."""
    if 'total_count' in data and ('check_runs' in data or
                                  'workflow_runs' in data):
        return None
    message = data.get('message')
    status = data.get('status')
    if type(status) is str and status.isdigit():
        status = int(status)
    text = message.lower() if type(message) is str else ''
    if type(status) is int and status >= 400:
        if status == 429 or any(item in text for item in _RATE_HINTS):
            return GITHUB_CHECK_READER_RATE_LIMITED
        if status in (401, 403) or any(
                item in text for item in _PERMISSION_HINTS):
            return GITHUB_CHECK_READER_PERMISSION_DENIED
        return GITHUB_CHECK_READER_READ_FAILED
    if text:
        if any(item in text for item in _RATE_HINTS):
            return GITHUB_CHECK_READER_RATE_LIMITED
        if any(item in text for item in _PERMISSION_HINTS):
            return GITHUB_CHECK_READER_PERMISSION_DENIED
        return GITHUB_CHECK_READER_READ_FAILED
    return None


def _encoded_size(value, max_bytes):
    try:
        encoded = json.dumps(value, separators=(',', ':'),
                             ensure_ascii=False).encode('utf-8')
    except Exception:
        raise _not_object()
    if len(encoded) > max_bytes:
        raise _Refusal(GITHUB_CHECK_READER_TOO_LARGE)


def _decode(raw, max_bytes):
    """Apply the size bound and decode one read answer to a JSON object."""
    if type(raw) is tuple and len(raw) == 2 and type(raw[0]) is int:
        status, body = raw
        if status == 429:
            raise _Refusal(GITHUB_CHECK_READER_RATE_LIMITED)
        if status in (401, 403):
            if type(body) is dict:
                code = _api_error_code(body)
                if code is not None:
                    raise _Refusal(code)
            raise _Refusal(GITHUB_CHECK_READER_PERMISSION_DENIED)
        if status >= 400:
            raise _Refusal(GITHUB_CHECK_READER_READ_FAILED)
        raw = body

    if type(raw) is bytes:
        if len(raw) > max_bytes:
            raise _Refusal(GITHUB_CHECK_READER_TOO_LARGE)
        try:
            raw = raw.decode('utf-8')
        except Exception:
            raise _not_object()
    if type(raw) is str:
        try:
            size = len(raw.encode('utf-8'))
        except Exception:
            raise _not_object()
        if size > max_bytes:
            raise _Refusal(GITHUB_CHECK_READER_TOO_LARGE)
        try:
            value = json.loads(raw)
        except Exception:
            raise _not_object()
        if type(value) is not dict:
            raise _not_object()
        return value
    if type(raw) is dict:
        _encoded_size(raw, max_bytes)
        return raw
    raise _not_object()


def _read_object(read, path, max_bytes):
    try:
        raw = _invoke(read, path, max_bytes)
    except _Refusal:
        raise
    except Exception as exc:
        raise _Refusal(_exception_code(exc))
    data = _decode(raw, max_bytes)
    code = _api_error_code(data)
    if code is not None:
        raise _Refusal(code)
    return data


def _page_path(base, page):
    separator = '&' if '?' in base else '?'
    return f'{base}{separator}per_page={_PAGE_SIZE}&page={page}'


def _read_listing(read, base, key, max_bytes):
    """Read every page of one GitHub listing and return it only when complete.

    A malformed first-page envelope is returned unchanged so the pure judge
    refuses it with its own code; a page that cannot be read completely after
    a well-formed first page refuses as a reader incomplete read, never as a
    part of the listing.
    """
    items = []
    total_count = None
    page = 1
    while True:
        if page > _MAX_PAGES:
            raise _Refusal(GITHUB_CHECK_READER_INCOMPLETE)
        data = _read_object(read, _page_path(base, page), max_bytes)
        counted = data.get('total_count')
        runs = data.get(key)
        if (type(counted) is not int or counted < 0 or type(runs) is not list):
            if page == 1:
                return data
            raise _Refusal(GITHUB_CHECK_READER_INCOMPLETE)
        if total_count is None:
            total_count = counted
        elif counted != total_count:
            raise _Refusal(GITHUB_CHECK_READER_INCOMPLETE)
        items.extend(runs)
        if len(items) >= total_count:
            break
        if not runs:
            raise _Refusal(GITHUB_CHECK_READER_INCOMPLETE)
        page += 1
    if total_count is None or len(items) != total_count:
        raise _Refusal(GITHUB_CHECK_READER_INCOMPLETE)
    return {'total_count': total_count, key: items}


def _check_runs_path(repository, head_sha, check_name):
    quoted = _quote(check_name)
    return (f'repos/{repository}/commits/{head_sha}/check-runs'
            f'?filter=all&check_name={quoted}')


def _workflow_runs_path(repository, suite_id):
    return f'repos/{repository}/actions/runs?check_suite_id={suite_id}'


def _deciding_item(listing, run_id):
    for item in listing['check_runs']:
        if type(item) is dict and item.get('id') == run_id:
            return item
    return None


def _check_suite_id(item):
    suite = item.get('check_suite')
    if type(suite) is not dict:
        return None
    suite_id = suite.get('id')
    if type(suite_id) is not int or suite_id < 1:
        return None
    return suite_id


def _without_check_run(listing, run_id):
    """Return the complete listing without one passed-over check run."""
    items = [item for item in listing['check_runs']
             if type(item) is not dict or item.get('id') != run_id]
    return {'total_count': len(items), 'check_runs': items}


def _judge(listing, check_name, head_sha, app_id):
    """Return the pure judge's result, or refuse with its own code."""
    try:
        result = check_result(listing, check_name, head_sha, app_id)
    except GithubCheckResultError as refusal:
        code = refusal.code
        if type(code) is not str:
            code = GITHUB_CHECK_RESULT_INVALID
        raise _Refusal(code)
    if (type(result) is not CheckResult
            or type(result.status) is not str
            or (result.run_id is not None
                and (type(result.run_id) is not int or result.run_id < 1))):
        raise _invalid()
    if result.run_id is None and result.status != CHECK_RESULT_NOT_RUN:
        raise _invalid()
    return result


def _binding_answer(read, listing, run_id, workflow_listings, repository,
                    head_sha, workflow_path, app_id, max_bytes):
    """Return the binding answer of one check run.

    ``workflow_listings`` keeps the answers already read in this call, so the
    workflow run of one check suite is read at most once.
    """
    item = _deciding_item(listing, run_id)
    if item is None:
        raise _invalid()
    suite_id = _check_suite_id(item)
    if suite_id is None:
        return GITHUB_RUN_BINDING_INVALID
    if suite_id not in workflow_listings:
        workflow_listings[suite_id] = _without_ref(_read_object(
            read, _page_path(_workflow_runs_path(repository, suite_id), 1),
            max_bytes))
    answer = run_binding(item, workflow_listings[suite_id], repository,
                         head_sha, workflow_path, app_id)
    if (type(answer) is not str
            or (answer != GITHUB_RUN_BOUND
                and answer not in _RUN_BINDING_REFUSALS)):
        return GITHUB_RUN_BINDING_INVALID
    return answer


def _read(read, repository, head_sha, check_name, app_id, workflow_path,
          max_bytes):
    if (not callable(read) or not _is_repository(repository)
            or not _is_sha(head_sha) or not _is_check_name(check_name)
            or not _is_app_id(app_id) or not _is_workflow_path(workflow_path)
            or not _is_max_bytes(max_bytes)):
        raise _invalid()

    listing = _read_listing(
        read, _check_runs_path(repository, head_sha, check_name),
        'check_runs', max_bytes)
    result = _judge(listing, check_name, head_sha, app_id)
    if result.run_id is None:
        return CheckRead(result, GITHUB_RUN_BINDING_NO_RUN)

    newest = result
    workflow_listings = {}
    while result.run_id is not None:
        answer = _binding_answer(
            read, listing, result.run_id, workflow_listings, repository,
            head_sha, workflow_path, app_id, max_bytes)
        if answer != GITHUB_RUN_BINDING_EVENT_NOT_PUSH:
            return CheckRead(result, answer)
        listing = _without_check_run(listing, result.run_id)
        result = _judge(listing, check_name, head_sha, app_id)
    return CheckRead(newest, GITHUB_RUN_BINDING_EVENT_NOT_PUSH)


def read_check_result(*args, **kwargs):
    """Read one exact-head check and return its result and binding answer.

    ``read(path[, max_bytes])`` is the only data source.  ``repository`` is
    ``owner/name``, ``head_sha`` a full lower-case commit, ``check_name`` the
    configured GitHub check, ``app_id`` the trusted Actions app id,
    ``workflow_path`` the configured ``.github/workflows/...`` path and
    ``max_bytes`` the caller's size bound.  Inputs are validated before any
    read; the check name may hold any printable character and reaches the
    request path only percent-encoded.

    The answer is a :class:`CheckRead` holding the ``CheckResult`` and the
    binding answer for the check run that decided it: the newest check run of
    the name, head and app that is not refused with
    ``GITHUB_RUN_BINDING_EVENT_NOT_PUSH``.  So the newest push run decides,
    also when it failed, is unfinished or was cancelled.  Any other binding
    refusal is final at the run where it appears, and no older run is read
    once a run has decided.  When every check run is refused with that code,
    the answer is the newest one with it.  The workflow run of one check suite
    is read at most once in one call.

    A result that names no run reads no binding and carries the binding
    module's no-run value.  The check-result refusals pass through unchanged.
    A failed, malformed, oversized, rate-limited or unauthorised read gives
    its own fixed reader code with no result, so it is never mistaken for a
    PASS or a bound answer.
    This function never raises and writes nothing.
    """
    try:
        values = _arguments(args, kwargs)
        return _read(*values)
    except _Refusal as refusal:
        return CheckRead(None, refusal.code)
    except Exception:
        return CheckRead(None, GITHUB_CHECK_READER_INVALID)


# Common spellings of the one public entry; the canonical name is above.
read_check = read_check_result
read_github_check = read_check_result
read_check_reader = read_check_result
read_github_check_result = read_check_result
read_check_run = read_check_result
read_check_and_binding = read_check_result
read_check_binding = read_check_result
