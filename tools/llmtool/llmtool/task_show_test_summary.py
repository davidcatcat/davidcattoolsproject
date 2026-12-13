"""Read-only summary of the newest remote-test receipt for ``task show``.

The summary is built from the stored Task record only. It never reads a log,
runs a command or writes anything. A receipt whose shape is not the expected
one is reported as unreadable without echoing any of its content, and only the
already-screened ``failure_excerpt`` is copied as text.
"""

import re


_RESULTS = frozenset(('PASS', 'FAIL', 'TIMEOUT', 'SHA_MISMATCH',
                      'ADMISSION_DENIED', 'UNAVAILABLE', 'UNKNOWN'))
_ALLOWED_FIELDS = frozenset((
    'result', 'exit_code', 'source_sha', 'tree', 'fetch_head', 'modules',
    'identity', 'started_at', 'ended_at', 'elapsed_s', 'ran_total', 'final',
    'failures', 'log_bytes', 'log_sha256', 'remote_log_path', 'task_id',
    'run_id', 'executor_task', 'pm_session', 'command_digest', 'receipt_digest',
    'failure_excerpt', 'host', 'recorded_at', 'actions', 'module_results'))
_REQUIRED_FIELDS = ('result', 'source_sha', 'modules', 'ran_total', 'ended_at')
_SHA = re.compile(r'[0-9a-f]{40}')
_TIMESTAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?Z')
_MODULE = re.compile(r'[A-Za-z0-9_.-]{1,128}')
_HOST = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
_DEFAULT_HOST = 'ec2-1'


def _unreadable():
    return {'unreadable': True}


def _valid_receipt(receipt):
    """True when every field the summary reads has its expected shape."""
    if (type(receipt) is not dict or not set(receipt) <= _ALLOWED_FIELDS or
            any(field not in receipt for field in _REQUIRED_FIELDS)):
        return False
    if receipt['result'] not in _RESULTS:
        return False
    if type(receipt['source_sha']) is not str or _SHA.fullmatch(receipt['source_sha']) is None:
        return False
    if type(receipt['ended_at']) is not str or _TIMESTAMP.fullmatch(receipt['ended_at']) is None:
        return False
    modules = receipt['modules']
    if (type(modules) is not list or not modules or len(modules) > 32 or
            any(type(module) is not str or _MODULE.fullmatch(module) is None
                for module in modules)):
        return False
    if type(receipt['ran_total']) is not int or receipt['ran_total'] < 0:
        return False
    finals = receipt.get('final', [])
    if (type(finals) is not list or len(finals) > len(modules) or
            any(type(line) is not str for line in finals)):
        return False
    failures = receipt.get('failures', [])
    if (type(failures) is not list or len(failures) > 10 or
            any(type(module) is not str or module not in modules for module in failures)):
        return False
    if 'failure_excerpt' in receipt and type(receipt['failure_excerpt']) is not str:
        return False
    if 'host' in receipt and (type(receipt['host']) is not str or
                              _HOST.fullmatch(receipt['host']) is None):
        return False
    actions = receipt.get('actions')
    if actions is not None:
        if type(actions) is not dict:
            return False
        run_id = actions.get('run_id')
        if type(run_id) is not int or run_id <= 0:
            return False
    return True


def _place(receipt):
    """The recorded place: a hosted run, an EC2 host, or the legacy host."""
    actions = receipt.get('actions')
    if type(actions) is dict and type(actions.get('run_id')) is int:
        return f"github-actions run {actions['run_id']}"
    host = receipt.get('host')
    return host if type(host) is str else _DEFAULT_HOST


def summarize(record):
    """Return the newest receipt's summary, ``None`` when there is no receipt.

    A present but malformed newest receipt gives ``{'unreadable': True}``.
    """
    if type(record) is not dict:
        return None
    receipts = record.get('remote_test_receipts')
    if receipts is None:
        return None
    if type(receipts) is not list:
        return _unreadable()
    if not receipts:
        return None
    receipt = receipts[-1]
    if not _valid_receipt(receipt):
        return _unreadable()
    modules = receipt['modules']
    finals = receipt.get('final', [])
    failures = receipt.get('failures', [])
    actions = receipt.get('actions')
    hosted_run_id = (actions['run_id']
                     if type(actions) is dict and type(actions.get('run_id')) is int
                     else None)
    host = receipt.get('host')
    if type(host) is not str:
        host = None if hosted_run_id is not None else _DEFAULT_HOST
    no_final = [module for index, module in enumerate(modules)
                if index >= len(finals) or finals[index] == 'NO_FINAL']
    summary = {
        'result': receipt['result'],
        'source_sha': receipt['source_sha'],
        'commit': receipt['source_sha'],
        'place': _place(receipt),
        'host': host,
        'hosted_run_id': hosted_run_id,
        'ended_at': receipt['ended_at'],
        'module_count': len(modules),
        'ran_total': receipt['ran_total'],
        'cases': receipt['ran_total'],
        'failing_modules': list(failures),
        'failures': list(failures),
        'no_final_modules': no_final,
        'no_final': no_final,
    }
    if 'failure_excerpt' in receipt:
        summary['failure_excerpt'] = receipt['failure_excerpt']
    return summary


# A stable name for callers that describe the projection rather than the action.
test_summary = summarize
