"""#2680 P1-3 guard: review classification has one source, review_classify.

P1-2 added ``llmtool.review_classify``, the one place that classifies a review
claim item kind and a verdict word fail-closed. This test locks that in. It
parses the modules scoped by docs/design/review-reader-inventory-2680.md with
``ast`` and finds every function that reads a claim's purpose, kind or version,
or a verdict token, directly. A function found that is not on the baseline
fails the test.

What counts as a direct read (the detector, ``scan_source``). Each rule is on
one AST node and needs no run of the code under test:

* KEY: a read of the key ``purpose`` or ``review_kind``: ``x['purpose']``,
  ``x.get('purpose')`` or ``'purpose' in x`` (also ``not in``).
* KIND_WORD: a comparison (``==``, ``!=``, ``in``, ``not in``) with the string
  ``formal``, ``security`` or ``dispute_ruling``, alone or inside a literal
  tuple, list or set.
* VERSION: a comparison with the version boundary: the integer 90 or 91, or
  the names ``_SECURITY_VERSION_MIN``, ``_FIRST_SECURITY_VERSION`` and
  ``FORMAL_REVIEW_MAX_VERSION``.
* VERDICT: a comparison with the string ``REVIEW_PASS``, ``REVIEW_FAIL``,
  ``REVIEW_BLOCKED``, ``RULING`` or ``UPHELD``, or a comparison whose operand
  reads the key ``verdict`` (a ``receipt`` base is a different vocabulary and
  is not read here).

Not a direct read, so never found: a write (a dict literal, a keyword argument,
``x['purpose'] = v``), a comparison with a module constant such as
``review_classify.KIND_FORMAL``, and a comparison with a module-level set of
words (an explicit local eligibility set). Words read through a variable named
``status`` or ``outcome`` are not found either. That is a limit of the
detector, not a licence; the inventory lists those readers in its section 4.

The baseline is ``BASELINE``: the functions the inventory still lists as not
migrated (section 11 of the inventory). It may only shrink.

* A function found that is not on the baseline fails (a new reader).
* A baseline entry the detector no longer finds fails (the entry is stale).
* ``BASELINE`` must equal the table in section 11 of the inventory.

To remove a row when a slice migrates a reader onto review_classify: change
the reader so the detector no longer finds it, delete its entry from
``BASELINE`` below, and delete its row from section 11 of
docs/design/review-reader-inventory-2680.md, all in the same change. Never
add an entry to pass this test.

An exception (a function that must keep a raw read) needs a reason, a location,
a test and a revisit condition in section 12 of the inventory. Put it in
``EXCEPTIONS`` and add the row; the test checks all four cells. Modules that
never read a review claim item or verdict (the inventory's sections 9.1 and
9.2) are exempt as whole modules and are listed in ``EXEMPT_MODULES``, with the
same four cells in section 12.

The test reads files located from this test file, starts no subprocess, uses
no network, and contains no credential-shaped string.
"""

import ast
import re
import unittest
from pathlib import Path

from llmtool import review_classify


_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
_PACKAGE = _LLMTOOL_ROOT / 'llmtool'
_DOC = (_LLMTOOL_ROOT.parent.parent / 'docs' / 'design' /
        'review-reader-inventory-2680.md')

MODULE_LEVEL = '<module>'
WHOLE_MODULE = '*'

RULE_KEY = 'KEY'
RULE_KIND_WORD = 'KIND_WORD'
RULE_VERSION = 'VERSION'
RULE_VERDICT = 'VERDICT'

_KEY_NAMES = frozenset(('purpose', 'review_kind'))
_KIND_WORDS = frozenset(('formal', 'security', 'dispute_ruling'))
_VERDICT_WORDS = frozenset(('REVIEW_PASS', 'REVIEW_FAIL', 'REVIEW_BLOCKED',
                            'RULING', 'UPHELD'))
_VERDICT_KEY = 'verdict'
_VERDICT_KEY_OTHER_VOCABULARY = frozenset(('receipt',))
_VERSION_LIMITS = frozenset((90, 91))
_VERSION_NAMES = frozenset(('_SECURITY_VERSION_MIN', '_FIRST_SECURITY_VERSION',
                            'FORMAL_REVIEW_MAX_VERSION'))
_WORD_OPS = (ast.Eq, ast.NotEq, ast.In, ast.NotIn)

# Modules scanned: the reader modules of section 4 of the inventory.
SCANNED_MODULES = frozenset((
    'active_pm_inbox', 'arbiter_recovery', 'board_check_part2',
    'board_check_part3', 'chat_tui_events', 'chat_tui_status',
    'dispute_arbiter', 'github_events', 'lineage_counts',
    'merge_train_eligibility', 'repair_policy', 'review_dispatch',
    'review_repair', 'review_result', 'review_transcript', 'start_failure',
    'task_advance', 'task_completion', 'task_completion_part1', 'task_status',
    'task_store', 'task_submission_cli'))

# Modules of the inventory scope that never read a review claim item or a
# review verdict (sections 9.1 and 9.2 of the inventory).
EXEMPT_MODULES = frozenset((
    'authorization_ledger', 'opencode_foreground_host',
    'opencode_result_delivery', 'opencode_result_receipt', 'opencode_worker',
    'review_exchange', 'review_handoff', 'task_brief', 'task_review',
    'task_review_part2', 'task_verification'))

# Function-level exceptions: (module, qualified function). None today.
EXCEPTIONS = frozenset()

# The inventory's readers that are not yet migrated: (module, function).
# Section 11 of the inventory holds the same list. It may only shrink.
_BASELINE_BY_MODULE = {
    'active_pm_inbox': ('_higher_formal_claim',),
    'arbiter_recovery': ('recover',),
    'board_check_part3': ('_classify_task',),
    'chat_tui_events': ('_other_events',),
    'chat_tui_status': ('_formal_claim', '_repairing'),
    'dispute_arbiter': ('collect_claude_ruling',),
    'review_dispatch': (
        '_match_posted', '_parse_codex_review_inner', '_preflight',
        '_receipt_identity', '_refuse_version_used', '_replays_bound_verdict',
        '_review_return', 'dispatch_arbiter', 'dispatch_review'),
    'review_repair': ('_failed_event', '_no_code_finding'),
    'review_result': (
        '_claude_fail_result', '_comment_result_text',
        '_completed_claim_result', '_hold_claude_fail',
        '_record_claude_claim_usage', '_settle_candidate',
        'diagnosis_review_body', 'record_review_result', 'review_kind'),
    'review_transcript': ('claim_usage', 'truncated_fail_repost',
                          'unposted_verdict'),
    'task_advance': (
        '_ack_reviewer_events', '_advance_step', '_completed_codex_claim',
        '_completed_codex_pass_claim', '_completed_result_unrecordable',
        '_formal_claim_on', '_is_ruling_claim', '_is_ruling_comment',
        '_merge_pass_claim', '_merge_security_claim', '_merged_review_target',
        '_named_next_review_dispatch', '_review_blocked_replaced',
        '_review_event_claim', '_review_outcomes', '_review_pass_bound',
        '_security_comment_code', '_unknown_claim_next_dispatch', 'decide'),
    'task_completion': ('collect_github_evidence',),
    'task_status': ('_summary',),
    'task_store': (
        'TaskStore._update_record', 'TaskStore.create',
        'TaskStore.record_completion_event', '_arbiter_claim_transition_matches',
        '_matching_arbiter_claims', '_review_comment_result_changes',
        '_review_comment_result_transition', '_valid_arbitrate_ruling_binding',
        '_valid_review_comment_result', '_validate',
        '_validate_completion_events'),
    'task_submission_cli': (
        '_arbitrate_step_12', '_check_newer_formal_outcome',
        '_dispute_fail_verdict', '_dispute_ruling_claim',
        '_formal_pass_at_repair_head', '_formal_reviewed_heads',
        '_is_ruling_claim', '_repost_truncated_fail', '_replay_arbiter_claim',
        '_ruling_check', 'dispute_arbitrate'),
}

BASELINE = frozenset(
    (module, function)
    for module, functions in _BASELINE_BY_MODULE.items()
    for function in functions)


# ---------------------------------------------------------------- detector

def _str_const(node):
    if isinstance(node, ast.Constant) and type(node.value) is str:
        return node.value
    return None


def _subscript_key(node):
    key = node.slice
    if type(key).__name__ == 'Index':
        key = key.value
    return _str_const(key)


def _words(node):
    """String constants of a comparison operand: itself or a literal collection."""
    single = _str_const(node)
    if single is not None:
        return (single,)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return tuple(word for word in map(_str_const, node.elts)
                     if word is not None)
    return ()


def _read_key(node):
    """Return ``(constant key, base expression)`` of a mapping read, else Nones."""
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        return _subscript_key(node), node.value
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and
            node.func.attr == 'get' and node.args):
        return _str_const(node.args[0]), node.func.value
    return None, None


class _Scanner(ast.NodeVisitor):
    def __init__(self):
        self.findings = {}
        self._names = []
        self._functions = 0

    def _record(self, rule, node):
        name = '.'.join(self._names) if self._functions else MODULE_LEVEL
        self.findings.setdefault(name, []).append((rule, node.lineno))

    def _visit_function(self, node):
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit(node.args)
        if node.returns is not None:
            self.visit(node.returns)
        self._names.append(node.name)
        self._functions += 1
        for statement in node.body:
            self.visit(statement)
        self._functions -= 1
        self._names.pop()

    visit_FunctionDef = _visit_function
    visit_AsyncFunctionDef = _visit_function

    def visit_ClassDef(self, node):
        for decorator in node.decorator_list:
            self.visit(decorator)
        for base in node.bases:
            self.visit(base)
        for keyword in node.keywords:
            self.visit(keyword)
        self._names.append(node.name)
        for statement in node.body:
            self.visit(statement)
        self._names.pop()

    def visit_Subscript(self, node):
        key, _ = _read_key(node)
        if key in _KEY_NAMES:
            self._record(RULE_KEY, node)
        self.generic_visit(node)

    def visit_Call(self, node):
        key, _ = _read_key(node)
        if key in _KEY_NAMES:
            self._record(RULE_KEY, node)
        self.generic_visit(node)

    def visit_Compare(self, node):
        if (isinstance(node.ops[0], (ast.In, ast.NotIn)) and
                _str_const(node.left) in _KEY_NAMES):
            self._record(RULE_KEY, node)
        word_op = any(isinstance(op, _WORD_OPS) for op in node.ops)
        for operand in [node.left] + list(node.comparators):
            if word_op:
                words = _words(operand)
                if any(word in _KIND_WORDS for word in words):
                    self._record(RULE_KIND_WORD, node)
                if any(word in _VERDICT_WORDS for word in words):
                    self._record(RULE_VERDICT, node)
                key, base = _read_key(operand)
                if key == _VERDICT_KEY and not (
                        isinstance(base, ast.Name) and
                        base.id in _VERDICT_KEY_OTHER_VOCABULARY):
                    self._record(RULE_VERDICT, node)
            if (isinstance(operand, ast.Constant) and
                    type(operand.value) is int and
                    operand.value in _VERSION_LIMITS):
                self._record(RULE_VERSION, node)
            elif ((isinstance(operand, ast.Name) and
                   operand.id in _VERSION_NAMES) or
                  (isinstance(operand, ast.Attribute) and
                   operand.attr in _VERSION_NAMES)):
                self._record(RULE_VERSION, node)
        self.generic_visit(node)


def scan_source(source, filename='<source>'):
    """Return ``{qualified function: [(rule, line)]}`` for one module's text.

    A function nested in another function or a class gets a dotted name
    (``Class.method``, ``outer.inner``). A hit outside any function is under
    ``<module>``. Pure: no file, environment or import access.
    """
    scanner = _Scanner()
    scanner.visit(ast.parse(source, filename=filename))
    return scanner.findings


def scan_package(modules=SCANNED_MODULES, package=_PACKAGE):
    """Return ``{(module, function): [(rule, line)]}`` for the scanned modules."""
    found = {}
    for module in sorted(modules):
        path = package / (module + '.py')
        findings = scan_source(path.read_text(encoding='utf-8'), str(path))
        for function, hits in findings.items():
            found[(module, function)] = hits
    return found


def compare_to_baseline(found, baseline, exceptions):
    """Return ``(new, stale_baseline, stale_exceptions)``, each sorted.

    ``found`` is a collection of ``(module, function)``. ``new`` are found and
    on neither the baseline nor the exceptions. ``stale_baseline`` are baseline
    entries the detector no longer finds. ``stale_exceptions`` are exceptions
    that are not found or are also on the baseline.
    """
    found = set(found)
    baseline = set(baseline)
    exceptions = set(exceptions)
    new = sorted(found - baseline - exceptions)
    stale_baseline = sorted(baseline - found)
    stale_exceptions = sorted((exceptions - found) | (exceptions & baseline))
    return new, stale_baseline, stale_exceptions


def format_found(found, keys):
    lines = []
    for key in keys:
        hits = ', '.join(f'{rule}@{line}' for rule, line in found.get(key, ()))
        lines.append(f'{key[0]}.{key[1]}: {hits}')
    return '\n'.join(lines)


# --------------------------------------------------------- inventory parser

def doc_section(text, number):
    """Return the text of ``## <number>. ...`` up to the next ``## `` heading."""
    match = re.search(r'^## %d\. .*$' % number, text, re.M)
    if match is None:
        raise AssertionError(f'inventory section {number} is missing')
    rest = text[match.end():]
    following = re.search(r'^## ', rest, re.M)
    return rest if following is None else rest[:following.start()]


def table_rows(section):
    """Return the body rows of the first table of a section, cells stripped."""
    rows = []
    for line in section.splitlines():
        if not line.startswith('|'):
            continue
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        if all(set(cell) <= set('-: ') for cell in cells):
            continue
        rows.append(cells)
    return rows[1:]


def _bare(cell):
    return cell.strip('`').strip()


def doc_scope_modules(text):
    start = text.index('Scope: ')
    end = text.index('Searches (', start)
    return set(re.findall(r'`([a-z0-9_]+)`', text[start:end]))


# ------------------------------------------------------------------ fixtures

# A deliberately duplicated reader: a copy of the classifier in review_result.
DUPLICATED_KIND_READER = '''
def my_review_kind(item):
    if type(item) is not dict:
        return None
    if 'review_kind' in item:
        kind = item['review_kind']
        return kind if kind in ('formal', 'security') else None
    return 'formal' if item.get('version', 1) < 91 else None
'''

DUPLICATED_RULING_READER = '''
def is_ruling(claim):
    return claim.get('purpose') == 'dispute_ruling'
'''

DUPLICATED_VERDICT_READER = '''
def passed(result):
    return result.get('verdict') in ('PASS', 'FAIL')

def counts(outcome):
    return outcome == 'REVIEW_PASS'
'''

DUPLICATED_VERSION_READER = '''
_SECURITY_VERSION_MIN = 91

def is_security_version(version):
    return version >= _SECURITY_VERSION_MIN

def is_formal_version(version):
    return 1 <= version <= 90
'''

# A legitimate raw writer: it builds and stores the shape and reads nothing.
RAW_WRITER = '''
def build_claim(kind, state):
    claim = {'purpose': 'dispute_ruling', 'review_kind': 'formal',
             'state': state}
    claim['review_kind'] = kind
    claim['review_result'] = {'verdict': 'RULING', 'outcome': 'UPHELD'}
    return dict(claim, review_kind='security')

def post(store, text):
    return store.write(kind='formal', verdict='BLOCKED', text=text)
'''

# A legitimate validator of the stored shape: it names no kind, version or
# verdict word.
SHAPE_VALIDATOR = '''
_ALLOWED_KEYS = frozenset(('state', 'pr', 'head_sha'))

def valid_shape(item):
    return (type(item) is dict and set(item) <= _ALLOWED_KEYS and
            type(item.get('state')) is str)
'''

# An explicit local eligibility set: the words sit in a module-level set and
# the function compares with the set, not with a literal word.
LOCAL_ELIGIBILITY_SET = '''
_ELIGIBLE_OUTCOMES = frozenset(('REVIEW_PASS',))

def counts(outcome):
    return outcome in _ELIGIBLE_OUTCOMES
'''

# The same eligibility check with the words written in the comparison: found,
# so it needs a documented exception.
LOCAL_ELIGIBILITY_LITERAL = '''
def counts(outcome):
    return outcome in ('REVIEW_PASS',)
'''

# A reader migrated onto the one source: it compares with module constants.
MIGRATED_READER = '''
from llmtool import review_classify

def counts(item, word):
    kind = review_classify.classify_item_kind(item)
    place = review_classify.PLACE_EVENT_OUTCOME
    category = review_classify.classify_verdict_word(word, place)
    return (kind == review_classify.KIND_FORMAL and
            review_classify.eligible_to_pass(category))
'''

NESTED_NAMES = '''
class Store:
    flag = 'x' if 'purpose' in {} else 'y'

    def update(self, item):
        def inner():
            return item.get('purpose')
        return inner()

def outer(item):
    def inner(x):
        return x['review_kind']
    return inner(item)
'''


def _rules(findings):
    return {name: sorted({rule for rule, _ in hits})
            for name, hits in findings.items()}


class DetectorFixtureTests(unittest.TestCase):
    def test_duplicated_kind_reader_is_found(self):
        self.assertEqual(
            _rules(scan_source(DUPLICATED_KIND_READER)),
            {'my_review_kind': sorted((RULE_KEY, RULE_KIND_WORD,
                                       RULE_VERSION))})

    def test_duplicated_ruling_reader_is_found(self):
        self.assertEqual(
            _rules(scan_source(DUPLICATED_RULING_READER)),
            {'is_ruling': sorted((RULE_KEY, RULE_KIND_WORD))})

    def test_duplicated_verdict_reader_is_found(self):
        self.assertEqual(
            _rules(scan_source(DUPLICATED_VERDICT_READER)),
            {'passed': [RULE_VERDICT], 'counts': [RULE_VERDICT]})

    def test_duplicated_version_reader_is_found(self):
        self.assertEqual(
            _rules(scan_source(DUPLICATED_VERSION_READER)),
            {'is_security_version': [RULE_VERSION],
             'is_formal_version': [RULE_VERSION]})

    def test_raw_writer_is_not_found(self):
        self.assertEqual(scan_source(RAW_WRITER), {})

    def test_shape_validator_is_not_found(self):
        self.assertEqual(scan_source(SHAPE_VALIDATOR), {})

    def test_local_eligibility_set_is_not_found(self):
        self.assertEqual(scan_source(LOCAL_ELIGIBILITY_SET), {})

    def test_local_eligibility_literal_is_found(self):
        self.assertEqual(_rules(scan_source(LOCAL_ELIGIBILITY_LITERAL)),
                         {'counts': [RULE_VERDICT]})

    def test_migrated_reader_is_not_found(self):
        self.assertEqual(scan_source(MIGRATED_READER), {})

    def test_other_vocabulary_receipt_verdict_is_not_found(self):
        source = "def gate(receipt):\n    return receipt['verdict'] != 'BLOCKED'\n"
        self.assertEqual(scan_source(source), {})

    def test_bool_is_not_a_version_limit(self):
        source = 'def f(x):\n    return x == True\n'
        self.assertEqual(scan_source(source), {})

    def test_names_are_qualified_by_class_and_function(self):
        self.assertEqual(
            _rules(scan_source(NESTED_NAMES)),
            {MODULE_LEVEL: [RULE_KEY],
             'Store.update.inner': [RULE_KEY],
             'outer.inner': [RULE_KEY]})

    def test_hits_carry_line_numbers(self):
        findings = scan_source(DUPLICATED_RULING_READER)
        self.assertEqual({line for _, line in findings['is_ruling']}, {3})


class BaselineComparisonTests(unittest.TestCase):
    READER = ('mod', 'my_review_kind')
    OTHER = ('mod', 'other')

    def found_from(self, source):
        return {('mod', name) for name in scan_source(source)}

    def test_duplicated_reader_fails(self):
        found = self.found_from(DUPLICATED_KIND_READER)
        new, stale, stale_exceptions = compare_to_baseline(found, set(), set())
        self.assertEqual(new, [self.READER])
        self.assertEqual((stale, stale_exceptions), ([], []))

    def test_raw_writer_and_validator_pass(self):
        for source in (RAW_WRITER, SHAPE_VALIDATOR, LOCAL_ELIGIBILITY_SET,
                       MIGRATED_READER):
            with self.subTest(source=source[:30]):
                found = self.found_from(source)
                self.assertEqual(compare_to_baseline(found, set(), set()),
                                 ([], [], []))

    def test_baseline_entry_passes(self):
        found = self.found_from(DUPLICATED_KIND_READER)
        self.assertEqual(
            compare_to_baseline(found, {self.READER}, set()), ([], [], []))

    def test_explicit_local_eligibility_exception_passes(self):
        found = self.found_from(LOCAL_ELIGIBILITY_LITERAL)
        counts = ('mod', 'counts')
        self.assertEqual(compare_to_baseline(found, set(), set())[0], [counts])
        self.assertEqual(
            compare_to_baseline(found, set(), {counts}), ([], [], []))

    def test_new_entry_beside_a_baseline_entry_fails(self):
        found = {self.READER, self.OTHER}
        new, stale, _ = compare_to_baseline(found, {self.READER}, set())
        self.assertEqual((new, stale), ([self.OTHER], []))

    def test_migrated_reader_leaves_a_stale_baseline_entry(self):
        found = self.found_from(MIGRATED_READER)
        new, stale, _ = compare_to_baseline(found, {self.READER}, set())
        self.assertEqual((new, stale), ([], [self.READER]))

    def test_exception_that_is_not_found_or_is_baseline_is_stale(self):
        found = {self.READER}
        _, _, stale_exceptions = compare_to_baseline(
            found, {self.READER}, {self.READER, self.OTHER})
        self.assertEqual(stale_exceptions, sorted((self.READER, self.OTHER)))


class InventoryParserTests(unittest.TestCase):
    TEXT = ('# T\n\n## 1. One\n\nbody\n\n## 11. Eleven\n\n'
            '| A | B |\n| --- | --- |\n| `x` | y |\n| `z` | w |\n\n'
            '## 12. Twelve\n\n| C |\n| --- |\n| q |\n')

    def test_section_is_cut_at_the_next_heading(self):
        self.assertNotIn('Twelve', doc_section(self.TEXT, 11))
        self.assertIn('| `x` | y |', doc_section(self.TEXT, 11))

    def test_last_section_runs_to_the_end(self):
        self.assertIn('| q |', doc_section(self.TEXT, 12))

    def test_table_rows_drop_header_and_separator(self):
        self.assertEqual(table_rows(doc_section(self.TEXT, 11)),
                         [['`x`', 'y'], ['`z`', 'w']])

    def test_missing_section_is_an_error(self):
        with self.assertRaises(AssertionError):
            doc_section(self.TEXT, 13)


class RepositoryGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = _DOC.read_text(encoding='utf-8')
        cls.found = scan_package()

    def test_review_classify_is_the_one_source(self):
        self.assertNotIn('review_classify', SCANNED_MODULES)
        self.assertNotIn('review_classify', EXEMPT_MODULES)
        for name in ('classify_item_kind', 'classify_verdict_word',
                     'is_known', 'eligible_to_count', 'eligible_to_pass'):
            self.assertTrue(callable(getattr(review_classify, name)), name)

    def test_scanned_and_exempt_modules_cover_the_inventory_scope(self):
        self.assertEqual(SCANNED_MODULES & EXEMPT_MODULES, frozenset())
        self.assertEqual(SCANNED_MODULES | EXEMPT_MODULES,
                         doc_scope_modules(self.doc))
        for module in SCANNED_MODULES | EXEMPT_MODULES:
            self.assertTrue((_PACKAGE / (module + '.py')).is_file(), module)

    def test_baseline_modules_are_scanned(self):
        self.assertTrue({module for module, _ in BASELINE} <= SCANNED_MODULES)
        self.assertEqual(len(BASELINE),
                         sum(len(v) for v in _BASELINE_BY_MODULE.values()))

    def test_no_new_reader_and_no_stale_baseline_entry(self):
        new, stale, stale_exceptions = compare_to_baseline(
            self.found, BASELINE, EXCEPTIONS)
        self.assertEqual(
            new, [],
            '#2680 P1-3: a function reads a review claim kind, version or '
            'verdict word directly. Classify through llmtool.review_classify '
            'instead. If this reader is not yet migrated and the inventory '
            'does not list it, record it in section 4 and section 11 of '
            'docs/design/review-reader-inventory-2680.md first; a baseline '
            'entry is never added to pass this test. If it must keep a raw '
            'read, record an exception (reason, location, test, revisit '
            'condition) in section 12.\n' + format_found(self.found, new))
        self.assertEqual(
            stale, [],
            '#2680 P1-3: these baseline entries match no direct read any '
            'more, so the reader is migrated. Delete each entry from '
            'BASELINE in this test and its row from section 11 of '
            'docs/design/review-reader-inventory-2680.md in the same '
            'change:\n' + '\n'.join(f'{m}.{f}' for m, f in stale))
        self.assertEqual(
            stale_exceptions, [],
            'These exceptions are not found or are also on the baseline; '
            'remove them from EXCEPTIONS and section 12:\n' +
            '\n'.join(f'{m}.{f}' for m, f in stale_exceptions))

    def test_baseline_equals_the_inventory_unmigrated_rows(self):
        rows = table_rows(doc_section(self.doc, 11))
        self.assertTrue(rows, 'section 11 of the inventory has no rows')
        pairs = []
        for row in rows:
            self.assertEqual(len(row), 3, row)
            module, function, reference = row
            self.assertTrue(_bare(module) and _bare(function), row)
            self.assertTrue(
                re.match(r'(4\.[1-7]\b|none\b)', reference),
                f'section 11 row needs a section 4 reference or "none": {row}')
            pairs.append((_bare(module), _bare(function)))
        self.assertEqual(len(pairs), len(set(pairs)), 'duplicate rows')
        self.assertEqual(
            set(pairs), set(BASELINE),
            'BASELINE and section 11 of the inventory differ:\n'
            f'only in the inventory: {sorted(set(pairs) - set(BASELINE))}\n'
            f'only in BASELINE: {sorted(set(BASELINE) - set(pairs))}')

    def test_exceptions_are_recorded_in_the_inventory(self):
        rows = table_rows(doc_section(self.doc, 12))
        self.assertTrue(rows, 'section 12 of the inventory has no rows')
        recorded = set()
        for row in rows:
            self.assertEqual(len(row), 6, row)
            module, function, reason, location, test, revisit = row
            for cell in row:
                self.assertTrue(cell, f'empty cell in section 12 row: {row}')
            recorded.add((_bare(module), _bare(function)))
        whole_modules = {m for m, f in recorded if f == WHOLE_MODULE}
        functions = {(m, f) for m, f in recorded if f != WHOLE_MODULE}
        self.assertEqual(whole_modules, set(EXEMPT_MODULES))
        self.assertEqual(functions, set(EXCEPTIONS))


if __name__ == '__main__':
    unittest.main()
