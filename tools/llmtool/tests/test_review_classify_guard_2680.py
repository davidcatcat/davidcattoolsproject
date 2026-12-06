"""#2680 P1-3 guard: review classification has one source, review_classify.

P1-2 added ``llmtool.review_classify``, the one place that classifies a review
claim item kind and a verdict word fail-closed. This test locks that in. It
parses every module scoped by docs/design/review-reader-inventory-2680.md with
``ast`` and finds every function that reads a claim's purpose, kind or version,
or a verdict token, directly. A function found that is not on the baseline and
is not a documented exception fails the test.

What counts as a direct read (the detector, ``scan_source``). Each rule is on
one AST node and needs no run of the code under test:

* KEY: a read of the key ``purpose`` or ``review_kind``: ``x['purpose']``,
  ``x.get('purpose')`` or ``'purpose' in x`` (also ``not in``).
* KIND_WORD: a comparison (``==``, ``!=``, ``in``, ``not in``) with the string
  ``formal``, ``security`` or ``dispute_ruling``, alone or inside a literal
  tuple, list or set.
* VERSION: a read of the key ``version`` (``x['version']``,
  ``x.get('version')`` or ``'version' in x``), whatever it is compared with
  afterwards, or a comparison with the version boundary: the integer 90 or 91,
  or the names ``_SECURITY_VERSION_MIN``, ``_FIRST_SECURITY_VERSION`` and
  ``FORMAL_REVIEW_MAX_VERSION``.
* VERDICT: a read of the key ``verdict`` in any of those forms, also when the
  word is assigned to a variable first (``status = reply.get('verdict')``)
  and compared later, or a comparison with the string ``REVIEW_PASS``,
  ``REVIEW_FAIL``, ``REVIEW_BLOCKED``, ``RULING`` or ``UPHELD``. No variable
  name is exempt: a claim's ``review_result`` assigned to a variable named
  ``receipt`` and read there is found like any other read. A function that
  reads the key ``verdict`` of another vocabulary (a review dispatch or
  handoff receipt, inventory section 9.2) needs a function-level exception.
* VERDICT (plain word): a comparison (``==``, ``!=``, ``in``, ``not in``) with
  ``PASS``, ``FIX``, ``FAIL`` or ``BLOCKED``, alone or inside a literal tuple,
  list or set, when the other operand reads a verdict. The other operand reads
  a verdict when it holds a name, an attribute or a constant mapping key that
  contains ``verdict`` or ``outcome`` (``outcome == 'FAIL'``,
  ``handoff.verdict in ('PASS',)``), a regular expression group call
  (``match.group(2) == 'PASS'``), or a variable that the same function assigned
  from a regular expression group call (``status, v = m.groups()`` and later
  ``status == 'PASS'``). A literal collection that also holds a word outside
  those four (``('PASS', 'FAIL', 'TIMEOUT')``, ``('RUNNING', 'BLOCKED')``) is
  another vocabulary and is not read here.

Not a direct read, so never found: a write (a dict literal, a keyword argument,
``x['purpose'] = v``), a comparison with a module constant such as
``review_classify.KIND_FORMAL``, and a comparison with a module-level set of
words (an explicit local eligibility set). A plain word compared with a name
that carries none of the marks above (``state == 'BLOCKED'``,
``receipt.get('result') == 'PASS'``) is not found either: ``PASS``, ``FAIL`` and
``BLOCKED`` are also remote-test, observation and Task state words. Nor is a
word that reaches a comparison through a function argument or an attribute
read by ``getattr``. These are limits of the detector, not a licence; the
inventory lists those readers in its section 4.

Every module of the inventory scope is scanned (``SCANNED_MODULES``). There is
no exempt module. A function in a module that reads another vocabulary (an
OpenCode Worker receipt, a review dispatch or handoff receipt, a Reviewer
route) is a function-level exception (``EXCEPTIONS``).

The baseline is ``BASELINE``: the functions the inventory still lists as not
migrated and not reclassified (section 11 of the inventory). It may only
shrink.

* A function found that is not on the baseline fails (a new reader).
* A baseline entry the detector no longer finds fails (the entry is stale).
* ``BASELINE`` must equal the table in section 11 of the inventory.
* ``MERGE_TIME_BASELINE`` is the list of unmigrated readers at merge time. It
  is the ceiling: neither ``BASELINE`` nor a row of section 11 may hold a
  function that is not on it, so a reader added to both still fails.

Every ``MERGE_TIME_BASELINE`` entry is in exactly one of three recorded states:

* still in the baseline (``BASELINE``, a row of section 11);
* migrated (``MIGRATED``): the reader classifies through review_classify;
* reclassified as another vocabulary (``RECLASSIFIED``): by an Advisor ruling
  recorded on Issue #2680 the reader reads no stored verdict and no claim's
  kind, so it is a function exception (``EXCEPTIONS``, a row of section 12).

``BASELINE``, ``MIGRATED`` and ``RECLASSIFIED`` are disjoint and together equal
``MERGE_TIME_BASELINE``. An exception that is on the merge-time list is allowed
only if it is reclassified.

To remove a row when a slice migrates a reader onto review_classify: change
the reader so the detector no longer finds it, add its entry to ``MIGRATED``
below, and delete its row from section 11 of
docs/design/review-reader-inventory-2680.md, all in the same change. A
baseline entry leaves as reclassified only by an Advisor ruling recorded on
Issue #2680: add it to ``RECLASSIFIED`` and ``EXCEPTIONS``, delete its row
from section 11 and add its row to section 12, all in the same change. Never
edit ``MERGE_TIME_BASELINE``, and never add an entry or a row to pass this
test.

An exception (a function that must keep a raw read) needs a reason, a location,
a test and a revisit condition in section 12 of the inventory. Put it in
``EXCEPTIONS`` and add the row; the test checks all four cells.

The test reads files located from this test file (and writes small modules to
a temporary directory for the fixtures of ``scan_package``). It starts no
subprocess, uses no network, and contains no credential-shaped string.
"""

import ast
import re
import tempfile
import unittest
from pathlib import Path

from llmtool import review_classify


_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
_PACKAGE = _LLMTOOL_ROOT / 'llmtool'
_DOC = (_LLMTOOL_ROOT.parent.parent / 'docs' / 'design' /
        'review-reader-inventory-2680.md')

MODULE_LEVEL = '<module>'

RULE_KEY = 'KEY'
RULE_KIND_WORD = 'KIND_WORD'
RULE_VERSION = 'VERSION'
RULE_VERDICT = 'VERDICT'

RULE_REPLACEMENTS = {
    RULE_KEY: 'classify_item_kind',
    RULE_KIND_WORD: 'classify_item_kind',
    RULE_VERSION: 'classify_item_version',
    RULE_VERDICT: 'classify_verdict_word',
}

_KEY_NAMES = frozenset(('purpose', 'review_kind'))
_KIND_WORDS = frozenset(('formal', 'security', 'dispute_ruling'))
_VERDICT_WORDS = frozenset(('REVIEW_PASS', 'REVIEW_FAIL', 'REVIEW_BLOCKED',
                            'RULING', 'UPHELD'))
_VERDICT_KEY = 'verdict'
_PLAIN_WORDS = frozenset(('PASS', 'FIX', 'FAIL', 'BLOCKED'))
_VERDICT_NAME_PARTS = ('verdict', 'outcome')
_GROUP_CALLS = frozenset(('group', 'groups'))
_VERSION_KEY = 'version'
_VERSION_LIMITS = frozenset((90, 91))
_VERSION_NAMES = frozenset(('_SECURITY_VERSION_MIN', '_FIRST_SECURITY_VERSION',
                            'FORMAL_REVIEW_MAX_VERSION'))
_WORD_OPS = (ast.Eq, ast.NotEq, ast.In, ast.NotIn)

# Modules scanned: every module of the inventory scope (section 2 of the
# inventory). The test below checks this equals the scope the inventory names.
SCANNED_MODULES = frozenset((
    'active_pm_inbox', 'arbiter_recovery', 'authorization_ledger',
    'board_check_part2', 'board_check_part3', 'chat_tui_events',
    'chat_tui_status', 'dispute_arbiter', 'github_events', 'lineage_counts',
    'merge_train_eligibility', 'opencode_foreground_host',
    'opencode_result_delivery', 'opencode_result_receipt', 'opencode_worker',
    'repair_policy', 'repair_policy_lineage', 'review_dispatch',
    'review_exchange', 'review_handoff',
    'review_repair', 'review_result', 'review_transcript', 'start_failure',
    'task_advance', 'task_brief', 'task_completion', 'task_completion_part1',
    'task_review', 'task_review_part2', 'task_status', 'task_store',
    'task_submission_cli', 'task_verification'))

# Function-level exceptions: (module, qualified function). Each reads another
# vocabulary and has a row in section 12 of the inventory.
EXCEPTIONS = frozenset((
    ('opencode_result_delivery', '_locked'),
    ('opencode_result_receipt', '_validate_store_payload'),
    ('opencode_result_receipt', 'reserve_host_launch._reserve'),
    ('opencode_result_receipt', 'record_host_receipt._record'),
    ('opencode_result_receipt', 'record_preflight_receipt._record'),
    ('review_handoff', 'ReviewHandoffReceipt.__post_init__'),
    ('review_handoff', '_dispatch_review_handoff'),
    ('review_handoff', 'task_completion_adapter.adapt'),
    ('task_completion_part1', 'review_handoff_record'),
    ('task_completion_part1', 'review_repair_intent'),
    ('task_completion_part1', 'review_return_decision_allowed'),
    ('task_completion_part1', 'review_return_record'),
    ('task_completion_part1', 'validate_review_dispatch_receipt'),
    ('task_review', 'run_review'),
    ('task_review_part2', 'HostServices.__post_init__'),
    ('task_submission_cli', '_resume_review_result_return'),
    # Merge-time baseline entries reclassified as another vocabulary
    # (RECLASSIFIED below).
    ('start_failure', '_matches'),
    ('start_failure', 'repair_packet_shape_ok'),
))

# The inventory's readers that were not yet migrated when this guard merged:
# (module, function). The ceiling. Never edit it (see the module docstring).
_MERGE_TIME_BY_MODULE = {
    'active_pm_inbox': ('_higher_formal_claim', '_review_digest'),
    'arbiter_recovery': ('recover',),
    'board_check_part3': ('_classify_task',),
    'chat_tui_events': ('_dispute_entry_state', '_other_events'),
    'chat_tui_status': ('_formal_claim', '_repairing'),
    'dispute_arbiter': ('collect_claude_ruling',),
    # #2793: the reader moved with its function and keeps a baseline row under
    # the new module, rather than the old reclassified exception entry.
    'repair_policy_lineage': ('review_fail_count',),
    'review_dispatch': (
        '_match_posted', '_parse_agy_review', '_parse_codex_review_inner',
        '_preflight', '_receipt_identity', '_refusal_receipt_path',
        '_refuse_version_used', '_replays_bound_verdict', '_review_return',
        'dispatch_arbiter', 'dispatch_review', 'mark_refusal_rerun',
        'read_refusal_receipt'),
    'review_repair': (
        '_claim_bound_packet', '_failed_event', '_no_code_finding',
        '_record_repair_task', '_review_gate', '_stale_retry_head_claim',
        'repair_review'),
    'review_result': (
        '_claim_for', '_claude_fail_result', '_comment_result_text',
        '_comment_verdict', '_completed_claim_result', '_hold_claude_fail',
        '_record_claude_claim_usage', '_settle_candidate',
        'diagnosis_review_body', 'record_review_result', 'review_kind'),
    'review_transcript': ('claim_usage', 'truncated_fail_repost',
                          'unposted_verdict'),
    'start_failure': ('_matches', 'inherited_rca', 'repair_packet_shape_ok'),
    'task_advance': (
        '_ack_reviewer_events', '_advance_step', '_claim_version',
        '_claim_version_comments', '_completed_codex_claim',
        '_completed_codex_pass_claim', '_completed_result_unrecordable',
        '_events_for_claim', '_formal_claim_on', '_head_review_claim',
        '_is_ruling_claim', '_is_ruling_comment', '_merge_pass_claim',
        '_merge_security_claim', '_merged_review_target',
        '_named_next_review_dispatch', '_record_completed_codex_result',
        '_review_blocked_replaced', '_review_event_claim',
        '_review_event_claim.matches', '_review_event_id',
        '_review_fail_repaired', '_review_outcomes', '_review_pass_bound',
        '_review_refusal_rerun', '_review_verdict_absent',
        '_security_comment_code', '_stop_for_unrecordable',
        '_unknown_claim_next_dispatch', '_verdict_post_wait_result',
        'decide'),
    'task_completion': ('collect_github_evidence',),
    'task_completion_part1': ('_newer_claim_pending', 'is_formal_claude_pass'),
    'task_status': ('_summary',),
    'task_store': (
        'TaskStore._update_record', 'TaskStore.create',
        'TaskStore.record_completion_event', '_arbiter_claim_transition_matches',
        '_matching_arbiter_claims', '_review_comment_result_changes',
        '_review_comment_result_transition', '_valid_arbitrate_ruling_binding',
        '_valid_review_comment_result', '_validate',
        '_validate_completion_events', '_validate_review_disputes'),
    'task_submission_cli': (
        '_arbitrate_step_12', '_check_newer_formal_outcome',
        '_dispute_append', '_dispute_fail_verdict', '_dispute_rule_verified',
        '_dispute_ruling_claim', '_formal_pass_at_repair_head',
        '_formal_reviewed_heads', '_is_ruling_claim', '_post_caller_verdict',
        '_repost_truncated_fail', '_replay_arbiter_claim', '_ruling_check',
        '_validate_repair_packet', 'dispute_arbitrate'),
}

MERGE_TIME_BASELINE = frozenset(
    (module, function)
    for module, functions in _MERGE_TIME_BY_MODULE.items()
    for function in functions)

# Readers a slice has migrated onto review_classify since the merge. Add an
# entry here, and delete its row from section 11 of the inventory, in the same
# change that migrates the reader. Empty at merge time.
MIGRATED = frozenset((
    # active_pm_inbox
    ('active_pm_inbox', '_higher_formal_claim'),
    ('active_pm_inbox', '_review_digest'),
    # arbiter_recovery
    ('arbiter_recovery', 'recover'),
    # board_check_part3
    ('board_check_part3', '_classify_task'),
    # chat_tui_events
    ('chat_tui_events', '_dispute_entry_state'),
    ('chat_tui_events', '_other_events'),
    # chat_tui_status
    ('chat_tui_status', '_formal_claim'),
    ('chat_tui_status', '_repairing'),
    # dispute_arbiter
    ('dispute_arbiter', 'collect_claude_ruling'),
    # repair_policy
    # repair_policy_lineage (#2680: review_fail_count)
    ('repair_policy_lineage', 'review_fail_count'),
    # review_dispatch
    ('review_dispatch', '_match_posted'),
    ('review_dispatch', '_replays_bound_verdict'),
    ('review_dispatch', '_review_return'),
    # review_repair
    ('review_repair', '_claim_bound_packet'),
    ('review_repair', '_failed_event'),
    ('review_repair', '_no_code_finding'),
    ('review_repair', '_record_repair_task'),
    ('review_repair', '_stale_retry_head_claim'),
    # review_result
    ('review_result', '_claim_for'),
    ('review_result', '_claude_fail_result'),
    ('review_result', '_comment_result_text'),
    ('review_result', '_comment_verdict'),
    ('review_result', '_completed_claim_result'),
    ('review_result', '_hold_claude_fail'),
    ('review_result', '_record_claude_claim_usage'),
    ('review_result', '_settle_candidate'),
    ('review_result', 'diagnosis_review_body'),
    ('review_result', 'record_review_result'),
    # review_transcript
    ('review_transcript', 'claim_usage'),
    ('review_transcript', 'truncated_fail_repost'),
    ('review_transcript', 'unposted_verdict'),
    # start_failure
    # task_advance
    ('task_advance', '_is_ruling_claim'),
    # task_completion
    ('task_completion', 'collect_github_evidence'),
    # task_completion_part1
    ('task_completion_part1', '_newer_claim_pending'),
    ('task_completion_part1', 'is_formal_claude_pass'),
    # task_status
    ('task_status', '_summary'),
    # task_store
    # task_submission_cli
))

# Merge-time baseline entries reclassified as another vocabulary: they read no
# stored verdict and no claim's kind. Each is also in EXCEPTIONS with a row in
# section 12 of the inventory. start_failure._matches and
# repair_packet_shape_ok read the version key of a repair packet.
# repair_policy_lineage.review_fail_count is migrated (MIGRATED above): it
# classifies the heads map its callers build and a claim sequence through
# review_classify.
# An addition here needs an Advisor ruling recorded on Issue #2680.
RECLASSIFIED = frozenset((
    ('start_failure', '_matches'),
    ('start_failure', 'repair_packet_shape_ok'),
))

# The readers still not migrated and not reclassified. It may only shrink.
BASELINE = MERGE_TIME_BASELINE - MIGRATED - RECLASSIFIED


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


def _plain_words(node):
    """The plain verdict words of a comparison operand, else an empty tuple.

    The operand is a string constant or a literal tuple, list or set. Every
    string in it must be one of PASS, FIX, FAIL and BLOCKED: a collection that
    also holds another word is another vocabulary.
    """
    words = _words(node)
    if words and all(word in _PLAIN_WORDS for word in words):
        return words
    return ()


def _verdict_name(name):
    lowered = name.lower()
    return any(part in lowered for part in _VERDICT_NAME_PARTS)


def _is_group_call(node):
    """True for ``x.group(...)`` and ``x.groups()``: a regular expression read."""
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in _GROUP_CALLS)


def _reads_verdict(node, tainted):
    """True when a comparison operand reads a verdict (see the module docstring)."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and (_verdict_name(sub.id) or
                                          sub.id in tainted):
            return True
        if isinstance(sub, ast.Attribute) and _verdict_name(sub.attr):
            return True
        if _is_group_call(sub):
            return True
        key, _ = _read_key(sub)
        if key is not None and _verdict_name(key):
            return True
    return False


def _tainted_names(function):
    """Names the function assigns from a regular expression group call."""
    names = set()
    for sub in ast.walk(function):
        if isinstance(sub, ast.Assign):
            targets, value = sub.targets, sub.value
        elif isinstance(sub, (ast.AnnAssign, ast.NamedExpr)):
            targets, value = [sub.target], sub.value
        else:
            continue
        if value is None or not any(_is_group_call(n) for n in ast.walk(value)):
            continue
        for target in targets:
            for node in ast.walk(target):
                if isinstance(node, ast.Name):
                    names.add(node.id)
    return names


class _Scanner(ast.NodeVisitor):
    def __init__(self):
        self.findings = {}
        self._names = []
        self._functions = 0
        self._tainted = [frozenset()]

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
        self._tainted.append(frozenset(_tainted_names(node)))
        for statement in node.body:
            self.visit(statement)
        self._tainted.pop()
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

    def _record_key(self, key, node):
        if key in _KEY_NAMES:
            self._record(RULE_KEY, node)
        elif key == _VERSION_KEY:
            self._record(RULE_VERSION, node)
        elif key == _VERDICT_KEY:
            self._record(RULE_VERDICT, node)

    def _visit_read(self, node):
        key, _ = _read_key(node)
        self._record_key(key, node)
        self.generic_visit(node)

    visit_Subscript = _visit_read
    visit_Call = _visit_read

    def visit_Compare(self, node):
        if isinstance(node.ops[0], (ast.In, ast.NotIn)):
            self._record_key(_str_const(node.left), node)
        word_op = any(isinstance(op, _WORD_OPS) for op in node.ops)
        operands = [node.left] + list(node.comparators)
        if word_op:
            tainted = self._tainted[-1]
            for index, operand in enumerate(operands):
                if _plain_words(operand) and any(
                        _reads_verdict(other, tainted)
                        for position, other in enumerate(operands)
                        if position != index):
                    self._record(RULE_VERDICT, node)
                    break
        for operand in operands:
            if word_op:
                words = _words(operand)
                if any(word in _KIND_WORDS for word in words):
                    self._record(RULE_KIND_WORD, node)
                if any(word in _VERDICT_WORDS for word in words):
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
    """Return ``{(module, function): [(rule, line)]}`` for the given modules.

    Every named module is read and parsed; a missing module is an error.
    """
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


def outside_ceiling(entries, ceiling):
    """Return the sorted entries that are not on the ceiling (growth)."""
    return sorted(set(entries) - set(ceiling))


def missing_rule_replacements(rules, replacements=RULE_REPLACEMENTS, module=review_classify):
    """Return sorted rules that have no callable named replacement on module."""
    missing = []
    for rule in sorted(set(rules)):
        name = replacements.get(rule)
        if not name or not callable(getattr(module, name, None)):
            missing.append(rule)
    return missing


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


def doc_pairs(text):
    """Return the ``(module, function)`` rows of the table in section 11."""
    pairs = []
    for row in table_rows(doc_section(text, 11)):
        if len(row) != 3:
            raise AssertionError(f'section 11 row needs three cells: {row}')
        module, function, reference = row
        if not (_bare(module) and _bare(function)):
            raise AssertionError(f'section 11 row has an empty name: {row}')
        if re.match(r'(4\.[1-7]\b|none\b)', reference) is None:
            raise AssertionError(
                f'section 11 row needs a section 4 reference or "none": {row}')
        pairs.append((_bare(module), _bare(function)))
    return pairs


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

# A verdict read into a variable first and compared later (Reviewer F2).
ASSIGNED_VERDICT_READER = '''
def parse(reply):
    status = reply.get('verdict')
    if status == 'FIX':
        return 'marker FIX'
    return 'marker PASS' if status == 'PASS' else None

def settle(claim):
    word = claim['review_result']['verdict']
    return word in ('FAIL', 'FIX', 'BLOCKED')
'''

# A claim's stored result assigned to a variable named ``receipt``: the name
# does not make it another vocabulary (Reviewer F2).
RECEIPT_ALIAS_READER = '''
def settle(claim):
    receipt = claim['review_result']
    return receipt.get('verdict') == 'PASS'

def word(claim):
    receipt = claim['review_result']
    return receipt['verdict']
'''

# The derived outcome of a formal review compared with a plain word, and the
# other plain-word readers the key and REVIEW_* rules do not see (Reviewer F1).
PLAIN_WORD_READER = '''
def fail_count(heads):
    return sum(outcome == 'FAIL' for outcome in heads.values())

def passed(verdict):
    return verdict in ('PASS', 'FIX')

def blocked(record):
    return 'BLOCKED' == record.verdict

def stored(entry):
    return entry.get('outcome') != 'PASS'
'''

# A verdict word taken from a regular expression group.
GROUP_WORD_READER = '''
def is_pass(match):
    return match.group(2) == 'PASS'

def split(line):
    status, version = _PATTERN.fullmatch(line).groups()
    return status in ('FAIL', 'FIX') and version

def word_first(line):
    found = _PATTERN.search(line)
    word = found.group(1)
    return 'BLOCKED' == word
'''

# The same words in another vocabulary: a Task or stage state, a remote-test
# result, a collection with a word outside the four, a module-level set.
OTHER_WORD_VOCABULARY = '''
_WORDS = frozenset(('PASS', 'FAIL'))

def gate(state, receipt, developer):
    if state == 'BLOCKED' or developer.get('state') == 'BLOCKED':
        return receipt.get('result') != 'FAIL'
    return receipt['result'] in ('PASS', 'FAIL', 'TIMEOUT', 'SHA_MISMATCH')

def stage(current):
    return current in ('BLOCKED', 'UNAVAILABLE', 'FAILED')

def eligible(word):
    return word in _WORDS

def opencode(receipt):
    return getattr(receipt, 'verdict', None) == 'BLOCKED'
'''

DUPLICATED_VERSION_READER = '''
_SECURITY_VERSION_MIN = 91

def is_security_version(version):
    return version >= _SECURITY_VERSION_MIN

def is_formal_version(version):
    return 1 <= version <= 90
'''

# A claim version read with no boundary in sight (Reviewer F1): it is compared
# with another version, or only tested for presence.
VERSION_KEY_READER = '''
def newer(claim, other):
    return other.get('version', 0) > claim['version']

def has_version(event):
    return 'version' in event

def same(item, wanted):
    version = item.get('version')
    return version == wanted
'''

# A legitimate raw writer: it builds and stores the shape and reads nothing.
RAW_WRITER = '''
def build_claim(kind, state):
    claim = {'purpose': 'dispute_ruling', 'review_kind': 'formal',
             'state': state, 'version': 1}
    claim['review_kind'] = kind
    claim['version'] = 2
    claim['review_result'] = {'verdict': 'RULING', 'outcome': 'UPHELD'}
    return dict(claim, review_kind='security')

def post(store, text):
    return store.write(kind='formal', verdict='BLOCKED', version=3, text=text)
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

    def test_verdict_assigned_to_a_variable_before_comparison_is_found(self):
        self.assertEqual(
            _rules(scan_source(ASSIGNED_VERDICT_READER)),
            {'parse': [RULE_VERDICT], 'settle': [RULE_VERDICT]})

    def test_verdict_read_is_found_without_any_comparison(self):
        source = "def get(reply):\n    return reply['verdict']\n"
        self.assertEqual(_rules(scan_source(source)),
                         {'get': [RULE_VERDICT]})

    def test_duplicated_version_reader_is_found(self):
        self.assertEqual(
            _rules(scan_source(DUPLICATED_VERSION_READER)),
            {'is_security_version': [RULE_VERSION],
             'is_formal_version': [RULE_VERSION]})

    def test_version_read_is_found_without_the_boundary(self):
        self.assertEqual(
            _rules(scan_source(VERSION_KEY_READER)),
            {'newer': [RULE_VERSION], 'has_version': [RULE_VERSION],
             'same': [RULE_VERSION]})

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

    def test_a_variable_named_receipt_is_not_exempt(self):
        self.assertEqual(
            _rules(scan_source(RECEIPT_ALIAS_READER)),
            {'settle': [RULE_VERDICT], 'word': [RULE_VERDICT]})
        source = "def gate(receipt):\n    return receipt['verdict'] != 'BLOCKED'\n"
        self.assertEqual(_rules(scan_source(source)),
                         {'gate': [RULE_VERDICT]})

    def test_receipt_reader_of_another_vocabulary_needs_an_exception(self):
        source = "def gate(receipt):\n    return receipt['verdict'] != 'BLOCKED'\n"
        found = {('mod', name) for name in scan_source(source)}
        gate = ('mod', 'gate')
        self.assertEqual(compare_to_baseline(found, set(), set())[0], [gate])
        self.assertEqual(
            compare_to_baseline(found, set(), {gate}), ([], [], []))

    def test_receipt_version_read_is_found(self):
        source = "def gate(receipt):\n    return receipt['version']\n"
        self.assertEqual(_rules(scan_source(source)),
                         {'gate': [RULE_VERSION]})

    def test_plain_verdict_word_compared_with_a_verdict_is_found(self):
        self.assertEqual(
            _rules(scan_source(PLAIN_WORD_READER)),
            {'fail_count': [RULE_VERDICT], 'passed': [RULE_VERDICT],
             'blocked': [RULE_VERDICT], 'stored': [RULE_VERDICT]})

    def test_plain_verdict_word_from_a_regular_expression_group_is_found(self):
        self.assertEqual(
            _rules(scan_source(GROUP_WORD_READER)),
            {'is_pass': [RULE_VERDICT], 'split': [RULE_VERDICT],
             'word_first': [RULE_VERDICT]})

    def test_plain_words_of_another_vocabulary_are_not_found(self):
        self.assertEqual(scan_source(OTHER_WORD_VOCABULARY), {})

    def test_a_plain_word_reader_in_any_scoped_module_fails(self):
        for module in sorted(SCANNED_MODULES):
            with self.subTest(module=module):
                found = {(module, name)
                         for name in scan_source(PLAIN_WORD_READER)}
                new, _, _ = compare_to_baseline(found, BASELINE, EXCEPTIONS)
                self.assertEqual(
                    new, sorted((module, name) for name in
                                ('fail_count', 'passed', 'blocked', 'stored')))

    def test_review_fail_count_shape_is_found(self):
        source = ("def review_fail_count(heads):\n"
                  "    return sum(outcome == 'FAIL' "
                  "for outcome in heads.values())\n")
        self.assertEqual(_rules(scan_source(source)),
                         {'review_fail_count': [RULE_VERDICT]})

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

    def test_a_new_reader_in_any_scoped_module_fails(self):
        # No module of the scope is exempt as a whole (Reviewer F3).
        for module in sorted(SCANNED_MODULES):
            with self.subTest(module=module):
                found = {(module, name)
                         for name in scan_source(DUPLICATED_RULING_READER)}
                new, _, _ = compare_to_baseline(found, BASELINE, EXCEPTIONS)
                self.assertEqual(new, [(module, 'is_ruling')])


class ScanPackageTests(unittest.TestCase):
    def write(self, package, modules):
        for name, source in modules.items():
            (package / (name + '.py')).write_text(source, encoding='utf-8')

    def test_every_named_module_is_scanned(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory)
            self.write(package, {'one': DUPLICATED_RULING_READER,
                                 'two': ASSIGNED_VERDICT_READER,
                                 'three': RAW_WRITER,
                                 'four': VERSION_KEY_READER})
            found = scan_package(('one', 'two', 'three', 'four'), package)
        self.assertEqual(
            {key[0] for key in found}, {'one', 'two', 'four'})
        self.assertEqual(
            set(found),
            {('one', 'is_ruling'), ('two', 'parse'), ('two', 'settle'),
             ('four', 'newer'), ('four', 'has_version'), ('four', 'same')})

    def test_a_module_that_is_not_named_is_not_scanned(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory)
            self.write(package, {'one': DUPLICATED_RULING_READER,
                                 'two': DUPLICATED_RULING_READER})
            found = scan_package(('one',), package)
        self.assertEqual(set(found), {('one', 'is_ruling')})

    def test_a_missing_module_is_an_error(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileNotFoundError):
                scan_package(('absent',), Path(directory))


class ShrinkOnlyTests(unittest.TestCase):
    CEILING = frozenset((('mod', 'a'), ('mod', 'b')))
    DOC = ('# T\n\n## 11. Baseline\n\n'
           '| Module | Function | Section 4 row |\n| --- | --- | --- |\n'
           '| `mod` | `a` | 4.1 `a` |\n'
           '| `mod` | `b` | none (not named in section 4) |\n'
           '%s\n## 12. Exceptions\n\n| C |\n| --- |\n| q |\n')

    def test_removing_an_entry_is_allowed(self):
        self.assertEqual(
            outside_ceiling({('mod', 'a')}, self.CEILING), [])

    def test_adding_an_entry_is_growth(self):
        self.assertEqual(
            outside_ceiling(self.CEILING | {('mod', 'c')}, self.CEILING),
            [('mod', 'c')])

    def test_a_reader_added_to_baseline_and_inventory_is_still_growth(self):
        text = self.DOC % '| `mod` | `c` | none (new) |\n'
        pairs = doc_pairs(text)
        self.assertEqual(pairs, [('mod', 'a'), ('mod', 'b'), ('mod', 'c')])
        baseline = set(pairs)
        # Baseline and inventory agree, and the new reader is found, so the
        # comparison with the found set alone would pass; the ceiling does not.
        self.assertEqual(
            compare_to_baseline(baseline, baseline, set()), ([], [], []))
        self.assertEqual(outside_ceiling(baseline, self.CEILING),
                         [('mod', 'c')])
        self.assertEqual(outside_ceiling(pairs, self.CEILING),
                         [('mod', 'c')])

    def test_the_inventory_after_a_migration_is_not_growth(self):
        text = self.DOC % ''
        pairs = doc_pairs(text.replace('| `mod` | `b` | none (not named in '
                                       'section 4) |\n', ''))
        self.assertEqual(pairs, [('mod', 'a')])
        self.assertEqual(outside_ceiling(pairs, self.CEILING), [])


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

    def test_a_section_11_row_needs_three_cells_and_a_reference(self):
        two_cells = ('## 11. T\n\n| A | B |\n| --- | --- |\n| `x` | `y` |\n')
        with self.assertRaises(AssertionError):
            doc_pairs(two_cells)
        bad_reference = ('## 11. T\n\n| A | B | C |\n| --- | --- | --- |\n'
                         '| `x` | `y` | see 4.1 |\n')
        with self.assertRaises(AssertionError):
            doc_pairs(bad_reference)


class RepositoryGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = _DOC.read_text(encoding='utf-8')
        cls.found = scan_package()

    def test_review_classify_is_the_one_source(self):
        self.assertNotIn('review_classify', SCANNED_MODULES)
        for name in ('classify_item_kind', 'classify_item_version',
                     'classify_verdict_word', 'is_known',
                     'eligible_to_count', 'eligible_to_pass'):
            self.assertTrue(callable(getattr(review_classify, name)), name)
        reported_rules = {rule for hits in self.found.values() for rule, _ in hits}
        all_rules = reported_rules | {RULE_KEY, RULE_KIND_WORD, RULE_VERSION, RULE_VERDICT}
        self.assertEqual(missing_rule_replacements(all_rules), [])

    def test_missing_rule_replacement_is_rejected(self):
        self.assertEqual(missing_rule_replacements({RULE_VERSION}, {}), [RULE_VERSION])
        self.assertEqual(
            missing_rule_replacements({RULE_VERSION}, {RULE_VERSION: 'no_such_fn'}),
            [RULE_VERSION])

    def test_scanned_modules_are_the_whole_inventory_scope(self):
        self.assertEqual(SCANNED_MODULES, doc_scope_modules(self.doc))
        for module in SCANNED_MODULES:
            self.assertTrue((_PACKAGE / (module + '.py')).is_file(), module)

    def test_baseline_modules_are_scanned(self):
        self.assertTrue({module for module, _ in BASELINE} <= SCANNED_MODULES)
        self.assertTrue(
            {module for module, _ in MERGE_TIME_BASELINE} <= SCANNED_MODULES)
        self.assertEqual(len(MERGE_TIME_BASELINE),
                         sum(len(v) for v in _MERGE_TIME_BY_MODULE.values()))

    def test_exceptions_are_scanned_modules(self):
        self.assertTrue({module for module, _ in EXCEPTIONS} <= SCANNED_MODULES)
        # An exception on the merge-time list is allowed only if reclassified.
        self.assertEqual(
            outside_ceiling(EXCEPTIONS & MERGE_TIME_BASELINE, RECLASSIFIED), [],
            'EXCEPTIONS holds a merge-time baseline entry that is not '
            'RECLASSIFIED.')

    def test_no_new_reader_and_no_stale_baseline_entry(self):
        new, stale, stale_exceptions = compare_to_baseline(
            self.found, BASELINE, EXCEPTIONS)
        self.assertEqual(
            new, [],
            '#2680 P1-3: a function reads a review claim kind, version or '
            'verdict word directly. Classify through llmtool.review_classify '
            'instead. If this reader is not yet migrated and the inventory '
            'does not list it, record it in section 4 of '
            'docs/design/review-reader-inventory-2680.md first; a baseline '
            'entry is never added to pass this test. If it must keep a raw '
            'read of another vocabulary, record an exception (reason, '
            'location, test, revisit condition) in section 12.\n' +
            format_found(self.found, new))
        self.assertEqual(
            stale, [],
            '#2680 P1-3: these baseline entries match no direct read any '
            'more, so the reader is migrated. Add each entry to MIGRATED in '
            'this test and delete its row from section 11 of '
            'docs/design/review-reader-inventory-2680.md in the same '
            'change:\n' + '\n'.join(f'{m}.{f}' for m, f in stale))
        self.assertEqual(
            stale_exceptions, [],
            'These exceptions are not found or are also on the baseline; '
            'remove them from EXCEPTIONS and section 12:\n' +
            '\n'.join(f'{m}.{f}' for m, f in stale_exceptions))

    def test_baseline_only_shrinks_from_the_merge_time_list(self):
        self.assertEqual(
            outside_ceiling(BASELINE, MERGE_TIME_BASELINE), [],
            'BASELINE holds a function that was not unmigrated at merge '
            'time. The baseline may only shrink.')
        self.assertEqual(
            outside_ceiling(MIGRATED, MERGE_TIME_BASELINE), [],
            'MIGRATED names a function that is not on MERGE_TIME_BASELINE.')
        self.assertEqual(
            outside_ceiling(RECLASSIFIED, MERGE_TIME_BASELINE), [],
            'RECLASSIFIED names a function that is not on '
            'MERGE_TIME_BASELINE.')
        # Every merge-time entry is in exactly one of the three states.
        self.assertEqual(BASELINE & MIGRATED, frozenset())
        self.assertEqual(BASELINE & RECLASSIFIED, frozenset())
        self.assertEqual(MIGRATED & RECLASSIFIED, frozenset())
        self.assertEqual(BASELINE | MIGRATED | RECLASSIFIED,
                         MERGE_TIME_BASELINE)
        for entry in sorted(MERGE_TIME_BASELINE):
            with self.subTest(entry=entry):
                states = [entry in BASELINE, entry in MIGRATED,
                          entry in RECLASSIFIED]
                self.assertEqual(states.count(True), 1, entry)

    def test_reclassified_readers_are_the_ruled_three(self):
        # Advisor ruling on Issue #2680: exactly these two merge-time
        # readers read another vocabulary. Any other member fails.
        # repair_policy_lineage.review_fail_count moved with #2793; it is
        # migrated, not in this reclassified set.
        self.assertEqual(
            RECLASSIFIED,
            frozenset((('start_failure', '_matches'),
                       ('start_failure', 'repair_packet_shape_ok'))),
            'RECLASSIFIED differs from the readers the Advisor ruling on '
            'Issue #2680 names. An addition needs an Advisor ruling recorded '
            'on Issue #2680.')
        self.assertTrue(RECLASSIFIED <= EXCEPTIONS,
                        'a reclassified reader must be a function exception')
        self.assertIn(('start_failure', 'inherited_rca'), BASELINE)

    def test_baseline_equals_the_inventory_unmigrated_rows(self):
        pairs = doc_pairs(self.doc)
        self.assertTrue(pairs, 'section 11 of the inventory has no rows')
        self.assertEqual(len(pairs), len(set(pairs)), 'duplicate rows')
        self.assertEqual(
            outside_ceiling(pairs, MERGE_TIME_BASELINE), [],
            'section 11 of the inventory holds a function that was not '
            'unmigrated at merge time. A row may be deleted when a slice '
            'migrates its reader, never added.')
        self.assertEqual(
            set(pairs), set(BASELINE),
            'BASELINE and section 11 of the inventory differ:\n'
            f'only in the inventory: {sorted(set(pairs) - set(BASELINE))}\n'
            f'only in BASELINE: {sorted(set(BASELINE) - set(pairs))}')

    def test_exceptions_are_recorded_in_the_inventory(self):
        rows = table_rows(doc_section(self.doc, 12))
        self.assertTrue(rows, 'section 12 of the inventory has no rows')
        recorded = []
        for row in rows:
            self.assertEqual(len(row), 6, row)
            module, function, reason, location, test, revisit = row
            for cell in row:
                self.assertTrue(cell, f'empty cell in section 12 row: {row}')
            self.assertTrue(location.startswith('section '), row)
            self.assertTrue(hasattr(RepositoryGuardTests, _bare(test)),
                            f'section 12 names a test that is not here: {row}')
            recorded.append((_bare(module), _bare(function)))
        self.assertEqual(len(recorded), len(set(recorded)), 'duplicate rows')
        self.assertEqual(set(recorded), set(EXCEPTIONS))


if __name__ == '__main__':
    unittest.main()
