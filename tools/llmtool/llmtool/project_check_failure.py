"""What the failed jobs behind one failed GitHub check of a project wrote (#5187).

A required check is often a summary job whose own log only says that another
job failed.  For one check at one exact commit, :func:`read_check_failure`
answers whether there is a cause to repair and, only then, gives the name of
each failed job of the same workflow run and its failing tests or the end of its log.

1. ``github_check_reader.read_check_result`` judges the check.  Only a check it
   calls failed and binds to the push run of that commit goes on.  The workflow
   run is taken from the very answers that judgment read, not read again.
2. That run and all its jobs must be finished.  There is a cause when a job
   other than the required check ended as failure, whatever else was cancelled
   beside it, or when the required check is the only failed job and no job of
   the run was cancelled or timed out.  Any other state is a fixed code and no
   text.
3. When the whole log of a failed job holds results of Python's unittest or of
   pytest, each failing test is named once, with each different line that says
   what its error was, in place of the end of the log.  Jobs with the same
   failures share one list.  The lists come first.  When not everything fits,
   the names go before the error lines and these before the ends of logs; no
   name is cut, and the first line of a list counts the tests it leaves out.
4. Any other log of a failed job is given up to the last error line GitHub marks,
   since only clean-up steps follow it, or else up to its end.  The required
   check comes last.  Logs are read for as many failed jobs as the total line
   and byte bounds allow with a useful least share for each; further failed
   jobs are only named, as far as the bound allows, and the rest are counted.

The text is untrusted.  It is cleaned by the job log reader of ``task_advance``
and held to the screen and the bounds of the CI repair excerpt in
``review_repair``.  A refused text is withheld as a whole, and so is the text
when a log that would be given holds a private-key block anywhere, since a cut
could leave only the body of the block, which the screen does not know.  A log
that cannot be read never changes the answer that the check failed.

GitHub is reached only through the caller's read function.  Nothing is printed
or stored, and the public entry never raises.
"""

from collections import defaultdict, deque
import json
import re
from typing import NamedTuple

# The check reader is reached through its flow module, as in
# check_evidence_assembly: its direct importers are a fixed list.
from . import github_check_flow
from .errors import LLMToolError
from .github_check_result import CHECK_RESULT_FAIL, _KNOWN_CONCLUSIONS
from .github_run_binding import GITHUB_RUN_BOUND

__all__ = [
    'CheckFailure',
    'LOG_TOO_LARGE',
    'LOG_UNREADABLE',
    'PROJECT_CHECK_FAILURE_FOUND',
    'PROJECT_CHECK_FAILURE_INVALID',
    'PROJECT_CHECK_FAILURE_JOBS_MISMATCH',
    'PROJECT_CHECK_FAILURE_JOBS_UNREADABLE',
    'PROJECT_CHECK_FAILURE_NO_CAUSE',
    'PROJECT_CHECK_FAILURE_NOT_FAILED',
    'PROJECT_CHECK_FAILURE_RUN_NOT_FINISHED',
    'TEXT_WITHHELD',
    'read_check_failure',
]

# There is a cause to repair; the only code that comes with a text.
PROJECT_CHECK_FAILURE_FOUND = 'PROJECT_CHECK_FAILURE_FOUND'
# The check passed, is pending or did not run at this commit.
PROJECT_CHECK_FAILURE_NOT_FAILED = 'PROJECT_CHECK_FAILURE_NOT_FAILED'
# The workflow run, or a job of it, has not ended.
PROJECT_CHECK_FAILURE_RUN_NOT_FINISHED = 'PROJECT_CHECK_FAILURE_RUN_NOT_FINISHED'
# Jobs were cancelled or timed out, and none but the required check failed.
PROJECT_CHECK_FAILURE_NO_CAUSE = 'PROJECT_CHECK_FAILURE_NO_CAUSE'
# The job list is not the one the failed check belongs to, for example because
# the run was started again in between.
PROJECT_CHECK_FAILURE_JOBS_MISMATCH = 'PROJECT_CHECK_FAILURE_JOBS_MISMATCH'

# The job list could not be read completely, or is malformed.
PROJECT_CHECK_FAILURE_JOBS_UNREADABLE = 'PROJECT_CHECK_FAILURE_JOBS_UNREADABLE'
# Malformed input, or an answer of the check reader that cannot be used.
PROJECT_CHECK_FAILURE_INVALID = 'PROJECT_CHECK_FAILURE_INVALID'

LOG_UNREADABLE = 'The log of this job is missing or could not be read.'
LOG_TOO_LARGE = 'The log of this job is too large to be read.'
TEXT_WITHHELD = (
    'The names and logs of the failed jobs were withheld: the check on emitted text '
    'refused them, because they may hold sensitive content. No text of them is given.')

_NAME_MAX_BYTES = 200
_OTHERS_MAX_BYTES = 500
# The fewest lines worth giving one job, its name included.
_JOB_MIN_LINES = 4
# The bytes kept free for the log of each job, its name not included.
_LOG_MIN_BYTES = 100

# The least part of an error line worth giving, or the whole of a shorter one.
_ERROR_MIN = 40

_JOB_HEAD = 'failed_job='
_OTHERS_HEAD = 'Also failed, log not given here: '
_TEST_HEAD = '- '
_ERROR_HEAD = '  '
_LIST_LINE = re.compile(r'failing_tests=([0-9]{1,9}) left_out=[0-9]{1,9}')

_DOUBLE_LINE, _SINGLE_LINE = '=' * 70, '-' * 70
_TRACEBACK = 'Traceback (most recent call last):'
_CHAINED = (
    'During handling of the above exception, another exception occurred:',
    'The above exception was the direct cause of the following exception:')
_UNITTEST_FAILURE = re.compile(r'(?:FAIL|ERROR): (\S.*)')
_UNITTEST_NAME = re.compile(r'(\S+) \(([^\s()]+)\)')
_UNITTEST_SUCCESS = re.compile(r'UNEXPECTED SUCCESS: (\S+ \([^\s()]+\))')
_UNITTEST_LOADER = 'unittest.loader._FailedTest'
# A description of several lines stands between the header and its line.
_UNITTEST_HEADER_LINES = 10
_PYTEST_BANNER = re.compile(r'=+ (.+?) =+')
_PYTEST_END = re.compile(
    r'[0-9]+ (?:failed|passed|errors?|skipped|deselected|xfailed|xpassed|warnings?)\b'
    r'.* in [0-9.]+s\b.*')
_PYTEST_TITLE = re.compile(r'_+ (?!_ )(.+?) _+')
_PYTEST_ERROR_TITLE = re.compile(r'ERROR (?:at (?:setup|teardown) of|collecting) ')
# What a section of one subtest adds to the name of its test.
_PYTEST_SUBTEST = re.compile(r'([^\s\[]+(?:\[.*?\])?) [\[(].*')
_PYTEST_CAPTURED = re.compile(r'-+ Captured .+ -+')
_PYTEST_ERROR = re.compile(r'E( +)(\S.*)')
_PYTEST_ENTRY = re.compile(r'(FAILED|ERROR) (\S.*)')
_PYTEST_SUB_ENTRY = re.compile(
    r'(?:[\[(].*)?SUBFAIL(?:ED)?.*? (?=[^\s:]+\.\w+::)')
_PYTEST_ID = re.compile(r'[^\s:]+\.\w+|[^:]+\.\w+::.+')

_PAGE_SIZE = 100
_MAX_PAGES = 1000
_COMPLETED = 'completed'
_FAILURE = 'failure'
_STOPPED = frozenset(('cancelled', 'timed_out'))


class CheckFailure(NamedTuple):
    """A fixed code, and a text only with ``PROJECT_CHECK_FAILURE_FOUND``."""

    code: str
    text: str = ''

    @property
    def found(self):
        return self.code == PROJECT_CHECK_FAILURE_FOUND


class _Refusal(Exception):
    """Internal carrier of one fixed code; never leaves the module."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _is_id(value):
    return type(value) is int and 1 <= value < 10 ** 19


def _failed_run(read, repository, head, check_name, app_id, workflow_path):
    """(workflow run, check run id) of the failed, bound check; else refuse."""
    check_runs, workflow_runs = [], []

    def recorded(path, max_bytes):
        answer = read(path, max_bytes)
        (check_runs if '/check-runs?' in path else workflow_runs).append(answer)
        return answer

    judged = github_check_flow.read_check_result(
        recorded, repository, head, check_name, app_id, workflow_path)
    if judged.result is None:
        raise _Refusal(judged.binding)
    if judged.status != CHECK_RESULT_FAIL:
        raise _Refusal(PROJECT_CHECK_FAILURE_NOT_FAILED)
    if judged.binding != GITHUB_RUN_BOUND:
        raise _Refusal(judged.binding)
    # The reader accepted these answers, so their shape is known here.
    suite, = {item['check_suite']['id'] for page in check_runs
              for item in json.loads(page)['check_runs']
              if item['id'] == judged.run_id}
    run, = (item for page in workflow_runs
            for item in json.loads(page)['workflow_runs']
            if item['check_suite_id'] == suite)
    if not _is_id(run.get('id')) or type(run.get('status')) is not str:
        raise _Refusal(PROJECT_CHECK_FAILURE_INVALID)
    return run, judged.run_id


def _job_list(read, repository, run_id):
    """Every job of the latest attempt of one run, or refuse."""
    jobs, limit = [], github_check_flow.DEFAULT_MAX_BYTES
    try:
        for page in range(1, _MAX_PAGES + 1):
            answer = read(
                f'repos/{repository}/actions/runs/{run_id}/jobs?filter=latest'
                f'&per_page={_PAGE_SIZE}&page={page}', limit)
            if type(answer) is not bytes or len(answer) > limit:
                break
            listing = json.loads(answer)
            total, items = listing['total_count'], listing['jobs']
            if type(total) is not int or type(items) is not list or not items:
                break
            jobs += items
            if len(jobs) >= total:
                # A job repeated across pages means that another one was missed.
                if len({job['id'] for job in jobs}) == len(jobs) == total:
                    return jobs
                break
    except Exception:
        pass
    raise _Refusal(PROJECT_CHECK_FAILURE_JOBS_UNREADABLE)


def _finished_jobs(read, repository, head, run_id):
    """Every job of the run; refuse unless all are valid and finished."""
    jobs = _job_list(read, repository, run_id)
    for job in jobs:
        if (type(job) is not dict or not _is_id(job.get('id'))
                or type(job.get('name')) is not str
                or type(job.get('status')) is not str):
            raise _Refusal(PROJECT_CHECK_FAILURE_JOBS_UNREADABLE)
        if job.get('run_id') != run_id or job.get('head_sha') != head:
            raise _Refusal(PROJECT_CHECK_FAILURE_JOBS_MISMATCH)
    if any(job['status'] != _COMPLETED for job in jobs):
        raise _Refusal(PROJECT_CHECK_FAILURE_RUN_NOT_FINISHED)
    if any(type(job.get('conclusion')) is not str
           or job['conclusion'] not in _KNOWN_CONCLUSIONS for job in jobs):
        raise _Refusal(PROJECT_CHECK_FAILURE_JOBS_UNREADABLE)
    return jobs


def _failed_jobs(jobs, check_run_id):
    """The failed jobs, the required check last; refuse when there is no cause."""
    # The check run of an Actions job has the id of the job.
    required = [job for job in jobs if job['id'] == check_run_id]
    if not required or required[0]['conclusion'] not in (_FAILURE, 'timed_out'):
        raise _Refusal(PROJECT_CHECK_FAILURE_JOBS_MISMATCH)
    others = [job for job in jobs
              if job['conclusion'] == _FAILURE and job['id'] != check_run_id]
    if not others and any(job['conclusion'] in _STOPPED for job in jobs):
        raise _Refusal(PROJECT_CHECK_FAILURE_NO_CAUSE)
    return others + [job for job in required if job['conclusion'] == _FAILURE]


def _error_line(body):
    """The line of one failure that says what its error was, or ''."""
    # With chained errors the last one is the error of the test.
    start = max((index + 1 for index, line in enumerate(body)
                 if line.strip() in _CHAINED), default=0)
    marked = [match for match in map(_PYTEST_ERROR.fullmatch, body[start:]) if match]
    if marked:
        # The error stands least indented; shown source code stands deeper.
        return min(marked, key=lambda match: len(match[1]))[2]
    if _TRACEBACK in body[start:]:
        start = body.index(_TRACEBACK, start) + 1
        for line in body[start:]:
            if line and not line[0].isspace():
                return line
    # An exception group is drawn with a frame.
    return next((line.strip()[2:] for line in body[start:]
                 if line.startswith('  | ') and not line[4:5].isspace()), '')


def _unittest_name(text):
    """One name for a test and all its subtests, alike for every Python version."""
    match = _UNITTEST_NAME.match(text)
    if not match:
        return text
    test, place = match.groups()
    if place.startswith(_UNITTEST_LOADER):
        return test
    if '.' in test:
        return match[0]
    return place if place.endswith('.' + test) else f'{place}.{test}'


def _unittest_failures(lines, add):
    for index, line in enumerate(lines):
        success = _UNITTEST_SUCCESS.match(line)
        if success:
            add(_unittest_name(success[1]), 'unexpected success')
            continue
        header = _UNITTEST_FAILURE.fullmatch(line)
        if not header or not index or lines[index - 1] != _DOUBLE_LINE:
            continue
        near = lines[index + 1:index + 1 + _UNITTEST_HEADER_LINES]
        if _SINGLE_LINE not in near:
            continue
        body = []
        for number in range(index + 2 + near.index(_SINGLE_LINE), len(lines)):
            # What follows is the next failure, the count or the captured output.
            if lines[number] in (_DOUBLE_LINE, _SINGLE_LINE, 'Stdout:', 'Stderr:'):
                break
            body.append(lines[number])
        add(_unittest_name(header[1]),
            _error_line(body) or next(filter(None, body), ''))


def _pytest_entry(line):
    """(kind, test id, error) of one line of the short summary, or None."""
    entry = _PYTEST_ENTRY.fullmatch(line)
    if entry:
        kind, text = entry.groups()
    else:
        subtest = _PYTEST_SUB_ENTRY.match(line[:4096])
        if not subtest:
            return None
        kind, text = 'FAILED', line[subtest.end():]
    name, error = text, ''
    bracket = text.find('[')
    for match in re.finditer(' - ', text):
        # A parameter may hold the same separator.
        if not 0 <= bracket < match.start() or text[match.start() - 1] == ']':
            name, error = text[:match.start()], text[match.end():]
            break
    return (kind, name, error) if _PYTEST_ID.fullmatch(name) else None


def _pytest_run(sections, entries, add):
    """The failures of one run of pytest: its summary, completed by its sections."""
    errors = defaultdict(deque)
    for kind, title, body in sections:
        errors[kind, title].append(_error_line(body))
    for kind, name, error in entries:
        base, bracket, parameters = name.partition('[')
        path, *inner = base.split('::')
        found = errors[kind, ('.'.join(inner) or path) + bracket + parameters]
        full = found.popleft() if found else ''
        # The summary cuts an error line to the width of the terminal.
        add(name, full if full and (not error or error.endswith('...')) else error)
    if not entries:
        for kind, title, body in sections:
            add(title, _error_line(body))


def _pytest_failures(lines, add):
    sections, entries, state, ended = [], [], None, False
    for line in lines:
        banner = _PYTEST_BANNER.fullmatch(line) if line.startswith('=') else None
        name = banner[1] if banner else line
        if banner and name in ('FAILURES', 'ERRORS', 'test session starts'):
            if ended or name == 'test session starts':
                _pytest_run(sections, entries, add)
                sections, entries, ended = [], [], False
            state = name
        elif banner and name == 'short test summary info':
            state = 'summary'
        elif _PYTEST_END.fullmatch(name):
            state, ended = None, True
        elif banner and (name in ('PASSES', 'XPASSES', 'XFAILURES')
                         or name.startswith(('warnings summary', 'slowest '))):
            state = None
        elif state == 'summary':
            entry = _pytest_entry(line)
            if entry:
                entries.append(entry)
        elif state in ('FAILURES', 'ERRORS'):
            title = _PYTEST_TITLE.fullmatch(line)
            if title:
                title = _PYTEST_ERROR_TITLE.sub('', title[1], count=1)
                title = title[len('[doctest] '):] if title.startswith('[doctest] ') else title
                subtest = _PYTEST_SUBTEST.fullmatch(title)
                sections.append(('FAILED' if state == 'FAILURES' else 'ERROR',
                                 subtest[1] if subtest else title, []))
                captured = False
            elif sections:
                captured = captured or _PYTEST_CAPTURED.fullmatch(line) is not None
                if not captured:
                    sections[-1][2].append(line)
    _pytest_run(sections, entries, add)


def _failing_tests(text):
    """[(name, [error line, ...]), ...] of every failing test a job log names."""
    lines = [line.rstrip() for line in text.splitlines()]
    tests = {}

    def add(name, error):
        errors = tests.setdefault(' '.join(name.split()), [])
        error = ' '.join(error.split())
        if error and error not in errors:
            errors.append(error)

    _unittest_failures(lines, add)
    _pytest_failures(lines, add)
    return list(tests.items())


def _same_failures(tests):
    """A key that is equal for the same failures, wherever a job ran them."""
    # An address or the name of a temporary file differs in each run.
    return frozenset(
        (name, frozenset(re.sub(r'\b0x[0-9a-fA-F]+|\btmp\w{8}\b', '*', error)
                         for error in errors)) for name, errors in tests)


def _read_log(read, repository, job_id):
    """(failing tests, lines) of one job log.

    The lines go up to the last marked error, or are a statement.  None when the
    log holds the opening line of a private-key block.
    """
    from . import high_debug, task_advance
    limit = task_advance._CI_JOB_LOG_HARD_CAP_BYTES
    try:
        raw = read(f'repos/{repository}/actions/jobs/{job_id}/logs', limit)
        if type(raw) is not bytes:
            return [], [LOG_UNREADABLE]
        if len(raw) > limit:
            return [], [LOG_TOO_LARGE]
        # GitHub starts a log with a byte order mark, which the screen refuses.
        text = raw.decode('utf-8-sig')
        # The cleaner also cuts the log to its end, so look before it does.
        whole = task_advance._ANSI_ESCAPE_RE.sub('', text).replace('\x1b', '')
        if dict(high_debug._SCREEN_RULES)['private_key'].search(whole):
            return None
        # The results of a test run can stand far before that end.
        tests = _failing_tests(task_advance._ACTIONS_TIMESTAMP_RE.sub('', whole))
        text = task_advance._ci_job_log_text(text)
    except Exception:
        return [], [LOG_UNREADABLE]
    lines = (text or '').rstrip().splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].lstrip().startswith(task_advance._ACTIONS_ERROR_PREFIX):
            return tests, lines[:index + 1]
    return tests, lines or [LOG_UNREADABLE]


def _size(text):
    return len(text.encode('utf-8', 'replace'))


def _shares(needs, total):
    """Split ``total`` evenly; what one does not need goes to the others."""
    shares = [0] * len(needs)
    left = len(needs)
    for index in sorted(range(len(needs)), key=needs.__getitem__):
        shares[index] = min(needs[index], max(total, 0) // left)
        total -= shares[index]
        left -= 1
    return shares


def _others_line(names):
    """One bounded line naming the failed jobs whose logs are not given."""
    line = _OTHERS_HEAD
    for index, name in enumerate(names):
        rest = f'and {len(names) - index} more'
        if _size(line + name) + len(rest) + 2 > _OTHERS_MAX_BYTES:
            return line + rest
        line += name + ('; ' if index + 1 < len(names) else '')
    return line


def _job_name(job):
    return ' '.join(job['name'].split()) or f"job {job['id']}"


def _short_name(name):
    return name.encode('utf-8', 'replace')[:_NAME_MAX_BYTES].decode('utf-8', 'ignore')


def _cut_error(error, limit, size):
    if size(error) <= limit:
        return error
    error = error[:max(limit - 3, 0)]
    while size(error) > max(limit - 3, 0):
        error = error[:-1]
    return error + '...'


def _lists_text(lists, max_lines, limit, size):
    """(text, given lines uncut) of lists of failing tests.

    A list is (job lines, count of its failing tests, [(name, [error, ...])]).
    ``size`` measures a text for ``limit``.  The job lines and the counts are
    always given.  Then come the names, in turn from each list and never cut,
    and with what is left the error lines, the first one of each test first.
    """
    def count_line(total, left_out):
        return f'failing_tests={total} left_out={left_out}'

    fixed = [line for heads, total, _ in lists for line in (*heads, count_line(total, total))]
    max_lines -= len(fixed)
    limit -= sum(size(line) + 1 for line in fixed) - 1
    named = []
    for rank in range(max((len(tests) for _, _, tests in lists), default=0)):
        for index, (_, _, tests) in enumerate(lists):
            if rank < len(tests) and max_lines > 0:
                need = size(_TEST_HEAD + tests[rank][0]) + 1
                if need <= limit:
                    named.append((index, rank))
                    max_lines -= 1
                    limit -= need
    errors, least = [], 0
    waiting = sorted((number, order) for order, (index, rank) in enumerate(named)
                     for number in range(len(lists[index][2][rank][1])))
    for number, order in waiting[:max(max_lines, 0)]:
        index, rank = named[order]
        error = lists[index][2][rank][1][number]
        extra = len(_ERROR_HEAD) + 1
        least += extra + min(size(error), _ERROR_MIN)
        if least > limit:
            break
        limit -= extra
        least -= extra
        errors.append((index, rank, error))
    given = defaultdict(list)
    shares = _shares([size(error) for _, _, error in errors], limit)
    for (index, rank, error), share in zip(errors, shares):
        given[index, rank].append(_cut_error(error, share, size))
    lines, uncut = [], [error for _, _, error in errors]
    for index, (heads, total, tests) in enumerate(lists):
        ranks = [rank for where, rank in named if where == index]
        lines += [*heads, count_line(total, total - len(ranks))]
        for rank in ranks:
            lines.append(_TEST_HEAD + tests[rank][0])
            lines += [_ERROR_HEAD + error for error in given[index, rank]]
    return '\n'.join(lines), uncut


def shorter_text(text, chars):
    """A text of this module that holds lists, in at most ``chars`` characters.

    None when it holds no list.  The order is the one of the text itself: the
    ends of the logs go first, then the error lines, then names of tests.
    """
    lines = text.split('\n')
    lists, at = [], 0
    while True:
        start = at
        while at < len(lines) and lines[at].startswith(_JOB_HEAD):
            at += 1
        count = _LIST_LINE.fullmatch(lines[at]) if start < at < len(lines) else None
        if not count:
            at = start
            break
        tests = []
        lists.append((lines[start:at], int(count[1]), tests))
        at += 1
        while at < len(lines):
            if lines[at].startswith(_TEST_HEAD):
                tests.append((lines[at][len(_TEST_HEAD):], []))
            elif tests and lines[at].startswith(_ERROR_HEAD):
                tests[-1][1].append(lines[at][len(_ERROR_HEAD):])
            else:
                break
            at += 1
    if not lists:
        return None
    if len(text) <= chars:
        return text
    rest = lines[at:]
    others = [rest.pop()] if rest and rest[-1].startswith(_OTHERS_HEAD) else []
    logs = []
    for line in rest:
        if line.startswith(_JOB_HEAD) or not logs:
            logs.append((line, []))
        else:
            logs[-1][1].append(line)
    fixed = [head for head, _ in logs] + others
    room = chars - sum(len(line) + 1 for line in fixed)
    shown = '\n'.join(lines[:at])
    if len(shown) > room:
        shown = _lists_text(lists, len(lines), room, len)[0]
    logs = [(head, '\n'.join(log)) for head, log in logs]
    shares = _shares([len(log) + 1 if log else 0 for _, log in logs], room - len(shown))
    parts = [shown]
    for (head, log), share in zip(logs, shares):
        parts += [head, log[len(log) - share + 1:] if share > 1 else '']
    parts = '\n'.join(part for part in parts + others if part)
    if len(parts) > chars:
        # Not even the names of the jobs fit; no line of them is cut.
        parts = parts[:chars + 1].rpartition('\n')[0]
    return parts


def _text(read, repository, failed):
    """The bounded and screened text of all failed jobs together."""
    from . import repair_policy, review_repair, task_submission_cli
    max_lines = min(repair_policy.ci_excerpt_max_lines(),
                    review_repair.CI_EXCERPT_MAX_LINES)
    # The repair packet also cuts its text at MAX_EXCERPT_CHARS, from the front;
    # as a byte bound this keeps the ends of the logs within every limit.
    max_bytes = min(review_repair.CI_EXCERPT_MAX_BYTES,
                    review_repair.MAX_EXCERPT_CHARS)
    names = [_job_name(job) for job in failed]
    short = [_short_name(name) for name in names]
    # The most jobs that leave each its least share; one job is always given.
    for count in range(min(len(failed), max(1, max_lines // _JOB_MIN_LINES)), 0, -1):
        heads = [_JOB_HEAD + name for name in short[:count]]
        tail = [_others_line(short[count:])] if short[count:] else []
        # One more byte for each line break around the parts.
        fixed = sum(_size(line) + 1 for line in heads + tail) + count
        if (count * _JOB_MIN_LINES + len(tail) <= max_lines
                and fixed + count * _LOG_MIN_BYTES <= max_bytes):
            break
    logs = [_read_log(read, repository, job['id']) for job in failed[:count]]
    if None in logs:
        return TEXT_WITHHELD

    groups = {}
    for head, (tests, _) in zip(heads, logs):
        if tests:
            groups.setdefault(_same_failures(tests), ([], len(tests), tests))[0].append(head)
    rest = [(head, lines) for head, (tests, lines) in zip(heads, logs) if not tests]
    heads, logs = [head for head, _ in rest], [lines for _, lines in rest]
    max_lines -= len(heads) + len(tail)
    max_bytes -= sum(_size(line) + 1 for line in heads + tail) + len(heads)
    parts, uncut = [], []
    if groups:
        # One byte less for the line break after the lists.
        lists, uncut = _lists_text(list(groups.values()), max_lines, max_bytes - 1, _size)
        parts = [lists]
        max_lines -= len(lists.splitlines())
        max_bytes -= _size(lists) + 1

    shares = _shares([len(lines) for lines in logs], max_lines)
    logs = ['\n'.join(lines[len(lines) - share:])
            for lines, share in zip(logs, shares)]
    shares = _shares([_size(log) for log in logs], max_bytes)
    for head, log, share in zip(heads, logs, shares):
        raw = log.encode('utf-8')
        parts += [head, raw[len(raw) - share:].decode('utf-8', 'ignore')]
    text = '\n'.join(part for part in parts + tail if part)
    try:
        # A cut can take away the part by which the screen knows a sensitive
        # text, so the same lines and names are screened uncut as well.
        # The names of the tests are never cut and stand in the text itself.
        whole = '\n'.join(names + uncut + logs)
        task_submission_cli._screen_text(whole, _size(whole))
        return task_submission_cli._screen_text(
            text, review_repair.CI_EXCERPT_MAX_BYTES + 1024)
    except LLMToolError:
        return TEXT_WITHHELD


def read_check_failure(read, repository, head, check_name, app_id, workflow_path):
    """Return the :class:`CheckFailure` of one GitHub check; never raise.

    ``read(path, max_bytes)`` is the signed-in read of the merge decision,
    ``repository`` is ``owner/name``, ``head`` the exact commit, ``check_name``
    the declared GitHub check, and ``app_id`` and ``workflow_path`` its trusted
    app and workflow.  Without a cause the code is one of this module, or the
    unchanged one of the check reader when GitHub could not be read or the
    check is not bound to the push run of the commit.
    """
    try:
        run, check_run_id = _failed_run(
            read, repository, head, check_name, app_id, workflow_path)
        if run['status'] != _COMPLETED:
            return CheckFailure(PROJECT_CHECK_FAILURE_RUN_NOT_FINISHED)
        jobs = _finished_jobs(read, repository, head, run['id'])
        failed = _failed_jobs(jobs, check_run_id)
        return CheckFailure(PROJECT_CHECK_FAILURE_FOUND,
                            _text(read, repository, failed))
    except _Refusal as refusal:
        return CheckFailure(refusal.code)
    except Exception:  # Fail closed: no other exception leaves the module.
        return CheckFailure(PROJECT_CHECK_FAILURE_INVALID)
