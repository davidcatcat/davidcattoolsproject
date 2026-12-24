"""#5086: per-requirement usage aggregation over a usage_export.py CSV.

Fixtures are made-up rows in temporary files and contain no credential-shaped
values (Owner #763 A). The tests pin usage_by_requirement.main and
usage_by_requirement.aggregate behaviour: rows of several Tasks of one
requirement are added up for each role, Tasks without a requirement appear
under UNMAPPED, unknown usage and missing numbers are shown as counts and
never look like zero use, bad input ends with exit code 2 and one fixed code
without any content of the files, the rows are sorted, and the script reads
its two files and writes nothing but its output.
"""

from __future__ import annotations

import csv
import io
import os
import sys
import tempfile
import unittest
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / 'scripts'
for path in (ROOT, SCRIPTS_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import usage_by_requirement as by_req  # noqa: E402

TASK_ONE = 'a' * 32
TASK_TWO = 'b' * 32
TASK_THREE = 'c' * 32
TASK_FOUR = 'd' * 32
REQ_ALPHA = 'req-alpha-1'
REQ_BETA = 'req-beta-2'
SENTINEL_MODEL = 'synthetic-model-sentinel-5086'


def _usage_row(task_id, role, usage_state, prompt='', cached='',
               completion='', total='', model='synthetic-model'):
    return {
        'day': '2026-01-02',
        'task_id': task_id,
        'role': role,
        'provider_or_route': 'profile-a',
        'model': model,
        'prompt_tokens': prompt,
        'completion_tokens': completion,
        'total_tokens': total,
        'cached_prompt_tokens': cached,
        'reasoning_tokens': '',
        'tool_calls': '',
        'usage_state': usage_state,
        'usage_reason': '',
        'entry_state': 'DEVELOPER_OUTCOME_UNKNOWN',
    }


def _write_usage_csv(path, rows):
    fields = by_req.USAGE_COLUMNS
    with open(path, 'w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields,
                                lineterminator='\n')
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _write_mapping_csv(path, rows):
    with open(path, 'w', encoding='utf-8', newline='') as handle:
        writer = csv.writer(handle, lineterminator='\n')
        writer.writerow(by_req.MAPPING_COLUMNS)
        for row in rows:
            writer.writerow(row)


def _read_output(stdout_text):
    reader = csv.DictReader(io.StringIO(stdout_text))
    return [tuple(row[column] for column in by_req.OUTPUT_COLUMNS)
            for row in reader], reader.fieldnames


def _run(usage_path, mapping_path):
    stdout = io.StringIO()
    stderr = io.StringIO()
    code = by_req.main([str(usage_path), str(mapping_path)],
                       stdout=stdout, stderr=stderr)
    return code, stdout.getvalue(), stderr.getvalue()


class UsageByRequirementBase(unittest.TestCase):
    """Temp files plus a temp HOME with the XDG homes removed or set."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.work = self.root / 'work'
        self.work.mkdir()
        env_patch = mock.patch.dict(os.environ, {'HOME': str(self.home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)


class AggregationTests(UsageByRequirementBase):
    def test_several_tasks_are_added_per_role_and_unmapped(self):
        usage = [
            _usage_row(TASK_ONE, 'developer', 'REPORTED',
                       prompt='10', cached='2', completion='12', total='22',
                       model=SENTINEL_MODEL),
            _usage_row(TASK_ONE, 'pm', 'REPORTED',
                       prompt='3', cached='1', completion='4', total='7'),
            _usage_row(TASK_TWO, 'developer', 'REPORTED',
                       prompt='5', cached='2', completion='8', total='13'),
            _usage_row(TASK_THREE, 'developer', 'REPORTED',
                       prompt='2', cached='', completion='3', total='5'),
        ]
        mapping = [(TASK_ONE, REQ_ALPHA), (TASK_TWO, REQ_ALPHA)]
        usage_path = self.work / 'usage.csv'
        mapping_path = self.work / 'mapping.csv'
        _write_usage_csv(usage_path, usage)
        _write_mapping_csv(mapping_path, mapping)
        code, stdout, stderr = _run(usage_path, mapping_path)
        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        rows, header = _read_output(stdout)
        self.assertEqual(header, list(by_req.OUTPUT_COLUMNS))
        # Byte-wise order: UNMAPPED (uppercase U) sorts before the lowercase
        # requirement names, so the unmapped row leads.
        expected = [
            (by_req.UNMAPPED, 'developer', '1', '0',
             '2', '0', '0', '1', '3', '0', '5', '0'),
            (REQ_ALPHA, 'developer', '2', '0',
             '15', '0', '4', '0', '20', '0', '35', '0'),
            (REQ_ALPHA, 'pm', '1', '0',
             '3', '0', '1', '0', '4', '0', '7', '0'),
        ]
        self.assertEqual(rows, expected)
        # The rows are sorted, so the same input gives the same output.
        self.assertEqual(rows, sorted(rows))
        rows_again, _ = _read_output(
            _run(usage_path, mapping_path)[1])
        self.assertEqual(rows, rows_again)
        # A different row order of the same input gives the same output.
        usage_path_shuffled = self.work / 'usage-shuffled.csv'
        _write_usage_csv(usage_path_shuffled,
                         [usage[2], usage[0], usage[3], usage[1]])
        rows_shuffled, _ = _read_output(
            _run(usage_path_shuffled, mapping_path)[1])
        self.assertEqual(rows, rows_shuffled)

    def test_task_named_twice_with_one_requirement_is_fine(self):
        usage = [
            _usage_row(TASK_ONE, 'developer', 'REPORTED',
                       prompt='1', cached='0', completion='1', total='2'),
        ]
        mapping = [(TASK_ONE, REQ_ALPHA), (TASK_ONE, REQ_ALPHA)]
        usage_path = self.work / 'usage.csv'
        mapping_path = self.work / 'mapping.csv'
        _write_usage_csv(usage_path, usage)
        _write_mapping_csv(mapping_path, mapping)
        code, stdout, stderr = _run(usage_path, mapping_path)
        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        rows, _ = _read_output(stdout)
        self.assertEqual(rows, [
            (REQ_ALPHA, 'developer', '1', '0',
             '1', '0', '0', '0', '1', '0', '2', '0')])

    def test_unknown_entries_are_counted_and_never_look_like_zero_use(self):
        usage = [
            # No usage number at all; the row must not read as zero use.
            _usage_row(TASK_ONE, 'pm', 'UNKNOWN'),
            _usage_row(TASK_ONE, 'developer', 'REPORTED',
                       prompt='4', cached='1', completion='6', total='10'),
            # A REPORTED entry whose prompt cell holds no number.
            _usage_row(TASK_TWO, 'developer', 'REPORTED',
                       prompt='', cached='2', completion='9', total='11'),
            # Not UNKNOWN and not REPORTED: not an unknown entry, and its
            # numbers are summed.
            _usage_row(TASK_FOUR, 'developer', 'ESTIMATED',
                       prompt='1', cached='0', completion='1', total='2'),
        ]
        mapping = [(TASK_ONE, REQ_ALPHA), (TASK_TWO, REQ_BETA)]
        usage_path = self.work / 'usage.csv'
        mapping_path = self.work / 'mapping.csv'
        _write_usage_csv(usage_path, usage)
        _write_mapping_csv(mapping_path, mapping)
        code, stdout, stderr = _run(usage_path, mapping_path)
        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        rows, _ = _read_output(stdout)
        self.assertEqual(rows, [
            (by_req.UNMAPPED, 'developer', '1', '0',
             '1', '0', '0', '0', '1', '0', '2', '0'),
            (REQ_ALPHA, 'developer', '1', '0',
             '4', '0', '1', '0', '6', '0', '10', '0'),
            # Unknown usage: counted, and every empty cell is counted as
            # missing instead of summed as 0.
            (REQ_ALPHA, 'pm', '1', '1',
             '0', '1', '0', '1', '0', '1', '0', '1'),
            (REQ_BETA, 'developer', '1', '0',
             '0', '1', '2', '0', '9', '0', '11', '0'),
        ])

    def test_aggregate_function_counts_same_as_main(self):
        usage = [
            _usage_row(TASK_ONE, 'developer', 'REPORTED',
                       prompt='7', cached='1', completion='3', total='10'),
            _usage_row(TASK_TWO, 'developer', 'UNKNOWN'),
        ]
        mapping = [(TASK_ONE, REQ_ALPHA)]
        rows = by_req.aggregate(usage, mapping)
        self.assertEqual(rows, [
            (by_req.UNMAPPED, 'developer', 1, 1, 0, 1, 0, 1, 0, 1, 0, 1),
            (REQ_ALPHA, 'developer', 1, 0, 7, 0, 1, 0, 3, 0, 10, 0),
        ])


class RefusalTests(UsageByRequirementBase):
    def test_missing_file_exits_2_with_fixed_code(self):
        usage = [_usage_row(TASK_ONE, 'pm', 'REPORTED',
                            prompt='1', cached='0', completion='1',
                            total='2', model=SENTINEL_MODEL)]
        usage_path = self.work / 'usage.csv'
        mapping_path = self.work / 'mapping.csv'
        _write_usage_csv(usage_path, usage)
        _write_mapping_csv(mapping_path, [(TASK_ONE, REQ_ALPHA)])
        for missing in (usage_path, mapping_path):
            with self.subTest(missing=str(missing.name)):
                code, stdout, stderr = _run(
                    self.work / 'absent-usage.csv' if missing is usage_path
                    else usage_path,
                    self.work / 'absent-mapping.csv'
                    if missing is mapping_path else mapping_path)
                self.assertEqual(code, 2)
                self.assertEqual(stderr, by_req.FILE_MISSING + '\n')
                self.assertEqual(stdout, '')

    def test_missing_column_exits_2_with_fixed_code(self):
        usage = [_usage_row(TASK_ONE, 'pm', 'REPORTED',
                            prompt='1', cached='0', completion='1',
                            total='2')]
        usage_path = self.work / 'usage.csv'
        mapping_path = self.work / 'mapping.csv'
        _write_usage_csv(usage_path, usage)
        _write_mapping_csv(mapping_path, [(TASK_ONE, REQ_ALPHA)])
        # A mapping file without its requirement column.
        with open(mapping_path, 'w', encoding='utf-8', newline='') as handle:
            handle.write('task_id\n' + TASK_ONE + '\n')
        code, stdout, stderr = _run(usage_path, mapping_path)
        self.assertEqual(code, 2)
        self.assertEqual(stderr, by_req.COLUMN_MISSING + '\n')
        self.assertEqual(stdout, '')
        # A usage file without one of its token columns.
        with open(usage_path, 'w', encoding='utf-8', newline='') as handle:
            handle.write('day,task_id,role\n2026-01-02,'
                         + TASK_ONE + ',pm\n')
        code, stdout, stderr = _run(usage_path, mapping_path)
        self.assertEqual(code, 2)
        self.assertEqual(stderr, by_req.COLUMN_MISSING + '\n')
        self.assertEqual(stdout, '')
        # An empty usage file has no columns at all.
        with open(usage_path, 'w', encoding='utf-8', newline='') as handle:
            handle.write('')
        code, stdout, stderr = _run(usage_path, mapping_path)
        self.assertEqual(code, 2)
        self.assertEqual(stderr, by_req.COLUMN_MISSING + '\n')
        self.assertEqual(stdout, '')

    def test_token_cell_not_a_whole_number_exits_2_with_fixed_code(self):
        for bad in ('1.5', 'abc', '-2'):
            with self.subTest(bad=bad):
                usage = [_usage_row(TASK_ONE, 'pm', 'REPORTED',
                                    prompt=bad, cached='0',
                                    completion='1', total='2')]
                usage_path = self.work / 'usage.csv'
                mapping_path = self.work / 'mapping.csv'
                _write_usage_csv(usage_path, usage)
                _write_mapping_csv(mapping_path, [(TASK_ONE, REQ_ALPHA)])
                code, stdout, stderr = _run(usage_path, mapping_path)
                self.assertEqual(code, 2)
                self.assertEqual(stderr,
                                 by_req.TOKEN_NOT_WHOLE_NUMBER + '\n')
                self.assertEqual(stdout, '')

    def test_task_named_twice_with_two_requirements_exits_2(self):
        usage = [_usage_row(TASK_ONE, 'pm', 'REPORTED',
                            prompt='1', cached='0', completion='1',
                            total='2')]
        usage_path = self.work / 'usage.csv'
        mapping_path = self.work / 'mapping.csv'
        _write_usage_csv(usage_path, usage)
        _write_mapping_csv(mapping_path,
                           [(TASK_ONE, REQ_ALPHA), (TASK_ONE, REQ_BETA)])
        code, stdout, stderr = _run(usage_path, mapping_path)
        self.assertEqual(code, 2)
        self.assertEqual(stderr, by_req.REQUIREMENT_CONFLICT + '\n')
        self.assertEqual(stdout, '')

    def test_refusals_carry_no_content_of_the_files(self):
        usage = [_usage_row(TASK_ONE, 'pm', 'REPORTED',
                            prompt='1', cached='0', completion='1',
                            total='2', model=SENTINEL_MODEL)]
        usage_path = self.work / 'usage.csv'
        mapping_path = self.work / 'mapping.csv'
        _write_usage_csv(usage_path, usage)
        _write_mapping_csv(mapping_path,
                           [(TASK_ONE, REQ_ALPHA), (TASK_ONE, REQ_BETA)])
        code, stdout, stderr = _run(usage_path, mapping_path)
        self.assertEqual(code, 2)
        for content in (SENTINEL_MODEL, TASK_ONE, REQ_ALPHA, REQ_BETA,
                        usage_path.name, mapping_path.name):
            self.assertNotIn(content, stdout + stderr)


class CommandBehaviourTests(UsageByRequirementBase):
    def test_writes_nothing_but_its_output(self):
        usage = [_usage_row(TASK_ONE, 'pm', 'REPORTED',
                            prompt='1', cached='0', completion='1',
                            total='2')]
        usage_path = self.work / 'usage.csv'
        mapping_path = self.work / 'mapping.csv'
        _write_usage_csv(usage_path, usage)
        _write_mapping_csv(mapping_path, [(TASK_ONE, REQ_ALPHA)])
        before = sorted(str(p) for p in self.root.rglob('*'))
        code, stdout, stderr = _run(usage_path, mapping_path)
        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        after = sorted(str(p) for p in self.root.rglob('*'))
        self.assertEqual(before, after)

    def test_wrong_argument_count_exits_2_with_fixed_code(self):
        # A fresh buffer per subTest: each main() appends its refusal, so a
        # shared buffer would accumulate one line per subTest.
        for argv in ([], [self.root / 'only-one.csv']):
            with self.subTest(argv=argv):
                stdout = io.StringIO()
                stderr = io.StringIO()
                code = by_req.main(list(argv), stdout=stdout,
                                   stderr=stderr)
                self.assertEqual(code, 2)
                self.assertEqual(stderr.getvalue(),
                                 by_req.ARGUMENTS_INVALID + '\n')
                self.assertEqual(stdout.getvalue(), '')

    def test_script_imports_only_the_standard_library(self):
        source = (SCRIPTS_DIR / 'usage_by_requirement.py').read_text(
            encoding='utf-8')
        modules = set()
        for line in source.splitlines():
            line = line.strip()
            if line.startswith('import '):
                for name in line[len('import '):].split(','):
                    modules.add(name.strip().split(' as ')[0].split('.')[0])
            elif line.startswith('from '):
                parts = line.split()
                modules.add(parts[1].split('.')[0])
        stdlib = set(sys.stdlib_module_names)
        self.assertTrue(modules, 'no imports found')
        self.assertTrue(modules <= stdlib,
                        'non-standard imports: %s'
                        % sorted(modules - stdlib))

    def test_main_accepts_injected_file_paths(self):
        usage = [_usage_row(TASK_ONE, 'developer', 'REPORTED',
                            prompt='2', cached='0', completion='3',
                            total='5')]
        usage_path = self.work / 'usage.csv'
        mapping_path = self.work / 'mapping.csv'
        _write_usage_csv(usage_path, usage)
        _write_mapping_csv(mapping_path, [(TASK_ONE, REQ_ALPHA)])
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = by_req.main(argv=['ignored', 'ignored'],
                           usage_file=str(usage_path),
                           mapping_file=str(mapping_path),
                           stdout=stdout, stderr=stderr)
        self.assertEqual(code, 0)
        self.assertEqual(stderr.getvalue(), '')
        rows, _ = _read_output(stdout.getvalue())
        self.assertEqual(rows, [
            (REQ_ALPHA, 'developer', '1', '0',
             '2', '0', '0', '0', '3', '0', '5', '0')])


if __name__ == '__main__':
    unittest.main()
