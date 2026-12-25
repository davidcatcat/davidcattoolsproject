#!/usr/bin/env python3
"""Per-requirement usage aggregation over a usage_export.py CSV.

A requirement often takes several Tasks, so one row per usage entry is too
fine a grain to see its cost. This script takes two file paths:

1. a CSV file in the form that ``usage_export.py`` prints, with the columns
   day, task_id, role, provider_or_route, model, prompt_tokens,
   completion_tokens, total_tokens, cached_prompt_tokens,
   reasoning_tokens, tool_calls, usage_state, usage_reason, entry_state;
2. a CSV file with the two columns task_id and requirement.

It prints one CSV row for each pair of requirement and role with the number
of entries, the number of entries whose usage is unknown, and the sums of
prompt_tokens, cached_prompt_tokens, completion_tokens and total_tokens.
For each of those four sums the row also shows how many entries had no
number for it, so an empty token cell is never counted as zero use without
a sign. A Task that the second file does not name is counted under the
requirement UNMAPPED, so nothing is left out.

Unknown usage: an entry is counted as unknown when its usage_state says
UNKNOWN and not REPORTED; its entries count and its empty cells are shown,
but no number is added to any sum for it.

The rows are sorted, so the same input gives the same output. A missing
file, a missing column, a token cell that is no whole number, or a Task
named twice with two different requirements ends the script with exit code
2 and one fixed code on the error output, without any content of the files.

The script uses the standard library only, reads the two files and writes
nothing but its output.
"""

from __future__ import annotations

import argparse
import csv
import sys

# Fixed refusals: each is printed alone on stderr, with nothing on stdout
# and nothing that carries content of the input files.
ARGUMENTS_INVALID = 'USAGE_BY_REQ_ARGUMENTS_INVALID'

FILE_MISSING = 'USAGE_BY_REQ_FILE_MISSING'
COLUMN_MISSING = 'USAGE_BY_REQ_COLUMN_MISSING'
TOKEN_NOT_WHOLE_NUMBER = 'USAGE_BY_REQ_TOKEN_NOT_WHOLE_NUMBER'
REQUIREMENT_CONFLICT = 'USAGE_BY_REQ_REQUIREMENT_CONFLICT'
REFUSALS = frozenset((FILE_MISSING, COLUMN_MISSING,
                      TOKEN_NOT_WHOLE_NUMBER, REQUIREMENT_CONFLICT))

UNMAPPED = 'UNMAPPED'
UNKNOWN = 'UNKNOWN'
REPORTED = 'REPORTED'

# The columns of the first input, exactly as usage_export.py prints them.
USAGE_COLUMNS = (
    'day', 'task_id', 'role', 'provider_or_route', 'model',
    'prompt_tokens', 'completion_tokens', 'total_tokens',
    'cached_prompt_tokens', 'reasoning_tokens', 'tool_calls',
    'usage_state', 'usage_reason', 'entry_state',
)

# The four sums, each shown with a sum and a count of entries that had no
# number for it.
SUM_FIELDS = ('prompt_tokens', 'cached_prompt_tokens',
              'completion_tokens', 'total_tokens')

MAPPING_COLUMNS = ('task_id', 'requirement')

OUTPUT_COLUMNS = (
    'requirement', 'role', 'entries', 'unknown_entries',
    'prompt_tokens_sum', 'prompt_tokens_missing',
    'cached_prompt_tokens_sum', 'cached_prompt_tokens_missing',
    'completion_tokens_sum', 'completion_tokens_missing',
    'total_tokens_sum', 'total_tokens_missing',
)


class Refusal(Exception):
    """A whole-command refusal; ``code`` is the only diagnostic detail."""

    def __init__(self, code):
        if code not in REFUSALS:
            raise ValueError(code)
        self.code = code
        super().__init__(code)


class _SilentArgumentError(Exception):
    """Raised when argument parsing fails, without echoing input."""


class _SilentArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise _SilentArgumentError()


def _read_rows(path, columns):
    """Read one CSV file as ``dict`` rows.

    A missing or unreadable file, a missing column, or a row that does not
    carry every column refuses the whole command.
    """
    try:
        with open(path, 'r', encoding='utf-8-sig', newline='') as handle:
            reader = csv.DictReader(handle)
            header = reader.fieldnames
            if header is None:
                header = []
            for column in columns:
                if column not in header:
                    raise Refusal(COLUMN_MISSING)
            rows = []
            for row in reader:
                if any(row.get(column) is None for column in columns):
                    raise Refusal(COLUMN_MISSING)
                rows.append({column: row[column] for column in columns})
    except OSError:
        raise Refusal(FILE_MISSING) from None
    return rows


def _rows_by_columns(rows, columns):
    """Coerce rows to ``{column: value}`` dicts for ``columns``.

    Rows may already be dicts (as read from a CSV file) or tuples of cell
    values in ``columns`` order; both forms describe the same rows.
    """
    result = []
    for row in rows:
        if isinstance(row, dict):
            result.append({column: row[column] for column in columns})
        else:
            cells = tuple(row)
            if len(cells) != len(columns):
                raise Refusal(COLUMN_MISSING)
            result.append(dict(zip(columns, cells)))
    return result


def _requirement_of(rows):
    """Return ``{task_id: requirement}`` from the second file.

    The same Task named twice with two different requirements refuses the
    command; naming it again with the same requirement is fine.
    """
    requirements = {}
    for row in rows:
        task_id = row['task_id']
        requirement = row['requirement']
        if task_id in requirements and requirements[task_id] != requirement:
            raise Refusal(REQUIREMENT_CONFLICT)
        requirements[task_id] = requirement
    return requirements


def _whole_number(text):
    """Return the cell's value as ``int``, or ``None`` for an empty cell.

    A non-empty cell must hold a whole number: digits only. A signed,
    decimal or otherwise non-numeric cell is not a whole number and so
    refuses the command.
    """
    if not isinstance(text, str):
        raise Refusal(TOKEN_NOT_WHOLE_NUMBER)
    stripped = text.strip()
    if stripped == '':
        return None
    if not stripped.isdigit():
        raise Refusal(TOKEN_NOT_WHOLE_NUMBER)
    return int(stripped, 10)


def aggregate(usage_rows, mapping_rows):
    """Return the sorted output rows as ``list[tuple]``.

    ``usage_rows`` and ``mapping_rows`` may be dicts or tuples of cells in
    the column order of ``USAGE_COLUMNS`` / ``MAPPING_COLUMNS``.

    One row per (requirement, role): entries, unknown_entries (usage_state
    says UNKNOWN and not REPORTED), and for each of the four SUM_FIELDS a
    sum over the entries that carry a number plus a count of the entries
    that had no number for it. Rows are sorted byte-wise, so the same input
    gives the same output.
    """
    usage_rows = _rows_by_columns(usage_rows, USAGE_COLUMNS)
    mapping_rows = _rows_by_columns(mapping_rows, MAPPING_COLUMNS)
    requirements = _requirement_of(mapping_rows)
    groups = {}
    for row in usage_rows:
        key = (requirements.get(row['task_id'], UNMAPPED), row['role'])
        bucket = groups.setdefault(key, {
            'entries': 0,
            'unknown': 0,
            **{field: {'sum': 0, 'missing': 0} for field in SUM_FIELDS},
        })
        bucket['entries'] += 1
        if row['usage_state'] == UNKNOWN:
            bucket['unknown'] += 1
        for field in SUM_FIELDS:
            number = _whole_number(row[field])
            if number is None:
                bucket[field]['missing'] += 1
            else:
                bucket[field]['sum'] += number
    output = []
    for (requirement, role), bucket in groups.items():
        values = [requirement, role, bucket['entries'], bucket['unknown']]
        for field in SUM_FIELDS:
            values.append(bucket[field]['sum'])
            values.append(bucket[field]['missing'])
        output.append(tuple(values))
    output.sort()
    return output


def main(argv=None, *, usage_file=None, mapping_file=None,
         stdout=None, stderr=None):
    """Print the CSV rows and return 0, or print a refusal and return 2."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    parser = _SilentArgumentParser(
        prog='usage_by_requirement.py',
        description='Per-requirement usage aggregation over a usage_export.py CSV.',
        add_help=False, allow_abbrev=False)
    parser.add_argument('usage_csv')
    parser.add_argument('mapping_csv')
    if argv is None:
        argv = sys.argv[1:]
    try:
        # Coerce first: argparse subscripts each argument string before the
        # error hook can run, so a non-string entry would otherwise escape
        # as a TypeError instead of the fixed refusal code.
        argv = [str(arg) for arg in argv]
        args = parser.parse_args(list(argv))
    except _SilentArgumentError:
        print(ARGUMENTS_INVALID, file=err)
        return 2
    try:
        if usage_file is None:
            usage_file = args.usage_csv
        if mapping_file is None:
            mapping_file = args.mapping_csv
        usage_rows = _read_rows(usage_file, USAGE_COLUMNS)
        mapping_rows = _read_rows(mapping_file, MAPPING_COLUMNS)
        output = aggregate(usage_rows, mapping_rows)
    except Refusal as refusal:
        print(refusal.code, file=err)
        return 2
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(OUTPUT_COLUMNS)
    writer.writerows(output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
