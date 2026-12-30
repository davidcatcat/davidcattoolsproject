"""What the failed jobs behind one failed GitHub check of a project wrote (#5187).

A required check is often a summary job whose own log only says that another
job failed.  For one check at one exact commit, :func:`read_check_failure`
answers whether there is a cause to repair and, only then, gives the name of
each failed job of the same workflow run and the end of its log.

1. ``github_check_reader.read_check_result`` judges the check.  Only a check it
   calls failed and binds to the push run of that commit goes on.  The workflow
   run is taken from the very answers that judgment read, not read again.
2. That run and all its jobs must be finished.  There is a cause when a job
   other than the required check ended as failure, whatever else was cancelled
   beside it, or when the required check is the only failed job and no job of
   the run was cancelled or timed out.  Any other state is a fixed code and no
   text.
3. The log of a failed job is given up to the last error line GitHub marks,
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

import json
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


def _log_lines(read, repository, job_id):
    """The lines of one job log up to its last marked error, or a statement.

    None when the log holds the opening line of a private-key block.
    """
    from . import high_debug, task_advance
    limit = task_advance._CI_JOB_LOG_HARD_CAP_BYTES
    try:
        raw = read(f'repos/{repository}/actions/jobs/{job_id}/logs', limit)
        if type(raw) is not bytes:
            return [LOG_UNREADABLE]
        if len(raw) > limit:
            return [LOG_TOO_LARGE]
        # GitHub starts a log with a byte order mark, which the screen refuses.
        text = raw.decode('utf-8-sig')
        # The cleaner also cuts the log to its end, so look before it does.
        whole = task_advance._ANSI_ESCAPE_RE.sub('', text).replace('\x1b', '')
        if dict(high_debug._SCREEN_RULES)['private_key'].search(whole):
            return None
        text = task_advance._ci_job_log_text(text)
    except Exception:
        return [LOG_UNREADABLE]
    lines = (text or '').rstrip().splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].lstrip().startswith(task_advance._ACTIONS_ERROR_PREFIX):
            return lines[:index + 1]
    return lines or [LOG_UNREADABLE]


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
    line = 'Also failed, log not given here: '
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
        heads = [f'failed_job={name}' for name in short[:count]]
        tail = [_others_line(short[count:])] if short[count:] else []
        # One more byte for each line break around the parts.
        fixed = sum(_size(line) + 1 for line in heads + tail) + count
        if (count * _JOB_MIN_LINES + len(tail) <= max_lines
                and fixed + count * _LOG_MIN_BYTES <= max_bytes):
            break
    logs = [_log_lines(read, repository, job['id']) for job in failed[:count]]
    if None in logs:
        return TEXT_WITHHELD

    shares = _shares([len(lines) for lines in logs],
                     max_lines - len(heads) - len(tail))
    logs = ['\n'.join(lines[len(lines) - share:])
            for lines, share in zip(logs, shares)]
    shares = _shares([_size(log) for log in logs], max_bytes - fixed)
    parts = []
    for head, log, share in zip(heads, logs, shares):
        raw = log.encode('utf-8')
        parts += [head, raw[len(raw) - share:].decode('utf-8', 'ignore')]
    text = '\n'.join(part for part in parts + tail if part)
    try:
        # A cut can take away the part by which the screen knows a sensitive
        # text, so the same lines and names are screened uncut as well.
        whole = '\n'.join(names + logs)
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
