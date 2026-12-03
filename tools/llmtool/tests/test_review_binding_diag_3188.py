"""#3188: a REVIEW_BINDING_LINE_MISSING refusal receipt carries a content-free diagnosis.

The diagnosis holds fixed words, booleans and counts only: whether any line
starts with the binding prefix, and which of task, run, contract and head
differ. It never holds reviewer text or a binding value.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import review_dispatch, task_advance, task_submission_cli
from llmtool.errors import LLMToolError
import test_review_dispatch as base
from test_review_dispatch import HEAD, setUpModule, tearDownModule  # noqa: F401

TASK = 'a' * 32
RUN = 'c' * 32
CONTRACT = 'd' * 64
# Values a Reviewer might return; none of them is an expected value.
WRONG = {'task': 'e' * 32, 'run': 'f' * 32, 'contract': '9' * 64, 'head': '8' * 40}
# Words of the reply that must never reach a receipt.
NOTE = 'reviewer-note-marker-xyz'
FIELDS = ('task', 'run', 'contract', 'head')


def _binding_line(*, task=TASK, run=RUN, contract=CONTRACT, head=HEAD):
    return (f'LLMTOOL-REVIEW-BINDING v1 task={task} run={run} '
            f'contract={contract} head={head}')


def _review_text(binding_lines, *, actor='Codex'):
    lines = [
        f'<!-- activity: type=review_verdict actor={actor} target=PM status=PASS -->',
        f'Verdict: PASS | Version: v1 | HEAD: {HEAD}',
        'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT',
        NOTE,
    ]
    return '\n'.join(lines + list(binding_lines))


def _differing(*names):
    """A binding line whose named fields hold a wrong value."""
    return _binding_line(**{name: WRONG[name] for name in names})


def _expected(*, present, prefix, well_formed, differs=()):
    return {'binding_line_present': present, 'prefix_lines': prefix,
            'well_formed_lines': well_formed, 'differs': list(differs),
            'reply_is_json_envelope': False, 'reply_envelope_prefix_lines': 0,
            'reply_envelope_well_formed_lines': 0}


def _envelope(expected):
    """The same diagnosis when the full reply is the parsed JSON envelope."""
    return dict(expected, reply_is_json_envelope=True,
                reply_envelope_prefix_lines=expected['prefix_lines'],
                reply_envelope_well_formed_lines=expected['well_formed_lines'])


# (name, binding lines, expected diagnosis)
CASES = (
    [('no binding line', [], _expected(present=False, prefix=0, well_formed=0))] +
    [(f'only {name} differs', [_differing(name)],
      _expected(present=True, prefix=1, well_formed=1, differs=(name,)))
     for name in FIELDS] +
    [('several fields differ', [_differing('task', 'contract', 'head')],
      _expected(present=True, prefix=1, well_formed=1,
                differs=('task', 'contract', 'head'))),
     ('all fields differ', [_differing(*FIELDS)],
      _expected(present=True, prefix=1, well_formed=1, differs=FIELDS)),
     ('prefix line is malformed',
      [f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} contract={CONTRACT[:-1]} '
       f'head={HEAD}'],
      _expected(present=True, prefix=1, well_formed=0)),
     ('closest of two lines is kept',
      [_differing('task', 'run'), _differing('head')],
      _expected(present=True, prefix=2, well_formed=2, differs=('head',))),
     # review_result matches the unstripped line, so trailing whitespace makes a
     # line not well formed (no field is reported as differing), and leading
     # whitespace means the line does not start with the prefix at all.
     ('exact line followed by a space',
      [_binding_line() + ' '],
      _expected(present=True, prefix=1, well_formed=0)),
     ('exact line preceded by a space',
      [' ' + _binding_line()],
      _expected(present=False, prefix=0, well_formed=0)),
     ('exact line preceded by a tab',
      ['\t' + _binding_line()],
      _expected(present=False, prefix=0, well_formed=0)),
     ('indented line next to an unindented malformed line',
      [' ' + _binding_line(), f'LLMTOOL-REVIEW-BINDING v1 task={TASK}'],
      _expected(present=True, prefix=1, well_formed=0)),
     ('differing line followed by a space',
      [_differing('head') + ' '],
      _expected(present=True, prefix=1, well_formed=0))])


def _diagnose(review):
    return review_dispatch._binding_diagnostic(
        review, task_id=TASK, run_id=RUN, contract_digest=CONTRACT, head=HEAD)


def _assert_content_free(test, diagnostic):
    text = json.dumps(diagnostic)
    test.assertNotIn(NOTE, text)
    for value in (*WRONG.values(), TASK, RUN, CONTRACT, HEAD, 'LLMTOOL'):
        test.assertNotIn(value, text)
    test.assertEqual(set(diagnostic), {
        'binding_line_present', 'prefix_lines', 'well_formed_lines', 'differs',
        'reply_is_json_envelope', 'reply_envelope_prefix_lines',
        'reply_envelope_well_formed_lines'})


class BindingDiagnosisTests(unittest.TestCase):
    def test_each_case_names_only_fixed_words_booleans_and_counts(self):
        for name, lines, expected in CASES:
            with self.subTest(case=name):
                diagnostic = _diagnose(_review_text(lines))
                self.assertEqual(diagnostic, expected)
                _assert_content_free(self, diagnostic)

    def test_a_line_with_the_prefix_not_at_the_line_start_is_not_counted(self):
        review = _review_text(['see: ' + _binding_line()])
        self.assertEqual(_diagnose(review),
                         _expected(present=False, prefix=0, well_formed=0))

    def test_diagnosis_follows_the_review_result_binding_rule(self):
        from llmtool import review_result
        for name, lines, expected in CASES:
            with self.subTest(case=name):
                matches = [review_result._CODEX_BINDING.fullmatch(line)
                           for line in lines]
                self.assertEqual(sum(m is not None for m in matches),
                                 expected['well_formed_lines'])

    def test_clean_binding_diagnostic_keeps_only_the_fixed_shape(self):
        good = _expected(present=True, prefix=1, well_formed=1, differs=('head', 'task'))
        self.assertEqual(
            review_dispatch._clean_binding_diagnostic(good),
            _expected(present=True, prefix=1, well_formed=1, differs=('task', 'head')))
        bad_values = [
            None, 'text', [],
            dict(good, differs=['not-a-field']),
            dict(good, differs='task'),
            dict(good, binding_line_present=1),
            dict(good, prefix_lines=True),
            dict(good, well_formed_lines='1'),
            dict(good, reply_is_json_envelope='yes'),
            dict(good, reply_envelope_prefix_lines=True),
            dict(good, reply_envelope_well_formed_lines='1'),
        ]
        for value in bad_values:
            with self.subTest(value=value):
                self.assertIsNone(review_dispatch._clean_binding_diagnostic(value))
        cleaned = review_dispatch._clean_binding_diagnostic(dict(good, extra=NOTE))
        self.assertNotIn('extra', cleaned)

    def test_clean_binding_diagnostic_keeps_the_envelope_facts(self):
        good = dict(_expected(present=True, prefix=1, well_formed=1, differs=('head',)),
                    reply_is_json_envelope=True, reply_envelope_prefix_lines=2,
                    reply_envelope_well_formed_lines=1)
        self.assertEqual(review_dispatch._clean_binding_diagnostic(good), good)

    def test_a_3188_diagnosis_without_envelope_keys_is_still_cleaned(self):
        old = {'binding_line_present': True, 'prefix_lines': 1,
               'well_formed_lines': 1, 'differs': ['head', 'task']}
        self.assertEqual(
            review_dispatch._clean_binding_diagnostic(old),
            {'binding_line_present': True, 'prefix_lines': 1,
             'well_formed_lines': 1, 'differs': ['task', 'head']})


class ParserDiagnosisTests(unittest.TestCase):
    """Both reviewer reply parsers that check the binding attach the diagnosis."""

    def _codex_refusal(self, review):
        raw = base._codex_event_stream(review)
        with patch.object(task_submission_cli, '_screen_text',
                          return_value=base.SCREENED_EXCERPT), \
                self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                raw, task_id=TASK, run_id=RUN, contract_digest=CONTRACT, head=HEAD)
        return raised.exception

    def _agy_refusal(self, review):
        task = {'task_id': TASK, 'run_id': RUN,
                'task_binding': {'contract_digest': CONTRACT},
                'developer': {'provider_profile': 'codex'}}
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_agy_review(
                base._agy_cli_reply(review), task=task, head=HEAD, version=1)
        return raised.exception

    def test_codex_parser_attaches_the_diagnosis_for_every_case(self):
        for name, lines, expected in CASES:
            with self.subTest(case=name):
                exc = self._codex_refusal(_review_text(lines))
                self.assertEqual(exc.review_failure_reason, 'REVIEW_BINDING_LINE_MISSING')
                self.assertEqual(exc.review_binding_diagnostic, _envelope(expected))
                for value in (*WRONG.values(), NOTE):
                    self.assertNotIn(value, str(exc))

    def test_agy_parser_attaches_the_diagnosis_for_every_case(self):
        for name, lines, expected in CASES:
            with self.subTest(case=name):
                exc = self._agy_refusal(_review_text(lines, actor='AGY'))
                self.assertEqual(exc.review_failure_reason, 'REVIEW_BINDING_LINE_MISSING')
                self.assertEqual(exc.review_binding_diagnostic, _envelope(expected))
                for value in (*WRONG.values(), NOTE):
                    self.assertNotIn(value, str(exc))

    def test_both_parsers_agree_on_the_same_reply(self):
        for name, lines, _expected_value in CASES:
            with self.subTest(case=name):
                codex = self._codex_refusal(_review_text(lines))
                agy = self._agy_refusal(_review_text(lines, actor='AGY'))
                self.assertEqual(codex.review_binding_diagnostic,
                                 agy.review_binding_diagnostic)

    def test_other_refusals_carry_no_binding_diagnosis(self):
        bad_status = base._codex_event_stream(
            _review_text([_binding_line()]).replace('Version: v1', 'Version: v2'))
        with patch.object(task_submission_cli, '_screen_text',
                          return_value=base.SCREENED_EXCERPT), \
                self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                bad_status, task_id=TASK, run_id=RUN, contract_digest=CONTRACT, head=HEAD)
        self.assertEqual(raised.exception.review_failure_reason, 'REVIEW_HEADER_MISMATCH')
        self.assertFalse(hasattr(raised.exception, 'review_binding_diagnostic'))

    def test_a_bound_reply_is_still_accepted(self):
        parsed = review_dispatch._parse_codex_review(
            base._codex_event_stream(_review_text([_binding_line()])),
            task_id=TASK, run_id=RUN, contract_digest=CONTRACT, head=HEAD)
        self.assertEqual(parsed['verdict'], 'PASS')


class ReceiptDiagnosisTests(unittest.TestCase):
    """The refusal receipt keeps the diagnosis and never the reply text."""

    setUp = base.ReviewRefusalReceiptTests.setUp
    tearDown = base.ReviewRefusalReceiptTests.tearDown
    _invoke_refusal = base.ReviewRefusalReceiptTests._invoke_refusal

    def _receipt_for(self, binding_lines):
        task = self.store.get(self.task_id)
        run_id = task['run_id']
        digest = task['task_binding']['contract_digest']
        review = _review_text(binding_lines)
        verdict = {'task_id': self.task_id, 'run_id': run_id, 'head': HEAD,
                   'verdict': 'PASS', 'review': review}
        events = [{'type': 'thread.started', 'thread_id': '0123456789abcdef'},
                  {'type': 'item.completed', 'item': {
                      'type': 'agent_message', 'text': json.dumps(verdict)}}]
        raw = '\n'.join(json.dumps(event) for event in events).encode('utf-8')

        def runner(**_kwargs):
            return review_dispatch._parse_codex_review(
                raw, task_id=self.task_id, run_id=run_id,
                contract_digest=digest, head=HEAD)

        with patch.object(task_submission_cli, '_screen_text',
                          return_value=base.SCREENED_EXCERPT), \
                self.assertRaises(LLMToolError) as raised:
            self._invoke_refusal(runner=runner)
        exc = raised.exception
        self.assertEqual(exc.review_failure_reason, 'REVIEW_BINDING_LINE_MISSING')
        path = Path(exc.review_refusal['receipt_path'])
        text = path.read_text(encoding='utf-8')
        return exc, json.loads(text), text, run_id, digest

    def _lines(self, run_id, digest, *wrong):
        values = {'task': self.task_id, 'run': run_id, 'contract': digest, 'head': HEAD}
        values.update({name: WRONG[name] for name in wrong})
        return [_binding_line(**values)]

    def test_receipt_holds_the_diagnosis_for_no_binding_line(self):
        _exc, receipt, text, _run, _digest = self._receipt_for([])
        self.assertEqual(receipt['binding_diagnostic'],
                         _envelope(_expected(present=False, prefix=0, well_formed=0)))
        self.assertIs(receipt['not_a_verdict'], True)
        self.assertNotIn(NOTE, text)

    def test_receipt_names_exactly_the_differing_field_for_each_field(self):
        for name in FIELDS:
            with self.subTest(field=name):
                self.tearDown()
                self.setUp()
                run_id = self.store.get(self.task_id)['run_id']
                digest = self.store.get(self.task_id)['task_binding']['contract_digest']
                _exc, receipt, text, _run, _digest = self._receipt_for(
                    self._lines(run_id, digest, name))
                self.assertEqual(
                    receipt['binding_diagnostic'],
                    _envelope(_expected(present=True, prefix=1, well_formed=1,
                                        differs=(name,))))
                self.assertNotIn(WRONG[name], text)
                self.assertNotIn(NOTE, text)

    def test_receipt_names_every_differing_field_when_several_differ(self):
        run_id = self.store.get(self.task_id)['run_id']
        digest = self.store.get(self.task_id)['task_binding']['contract_digest']
        _exc, receipt, text, _run, _digest = self._receipt_for(
            self._lines(run_id, digest, 'run', 'head'))
        self.assertEqual(
            receipt['binding_diagnostic'],
            _envelope(_expected(present=True, prefix=1, well_formed=1,
                                differs=('run', 'head'))))
        for value in WRONG.values():
            self.assertNotIn(value, text)
        self.assertNotIn(NOTE, text)

    def test_other_refusals_write_no_binding_diagnostic(self):
        task = self.store.get(self.task_id)

        def runner(**_kwargs):
            return review_dispatch._parse_codex_review(
                base._codex_event_stream('not json output'),
                task_id=self.task_id, run_id=task['run_id'],
                contract_digest=task['task_binding']['contract_digest'], head=HEAD)

        with patch.object(task_submission_cli, '_screen_text',
                          return_value=base.SCREENED_EXCERPT), \
                self.assertRaises(LLMToolError) as raised:
            self._invoke_refusal(runner=runner)
        receipt = json.loads(Path(raised.exception.review_refusal['receipt_path'])
                             .read_text(encoding='utf-8'))
        self.assertNotIn('binding_diagnostic', receipt)

    def test_writer_drops_a_malformed_diagnosis_and_keeps_the_receipt(self):
        path = review_dispatch._write_refusal_receipt(
            store=self.store, task_id=self.task_id, pr_number=42, head=HEAD, version=1,
            reviewer_task='reviewer-a', reason='REVIEW_BINDING_LINE_MISSING',
            excerpt_key='label', excerpt_val=review_dispatch.REVIEW_OUTPUT_ABSENT,
            binding_diagnostic={'differs': [NOTE]})
        receipt = json.loads(Path(path).read_text(encoding='utf-8'))
        self.assertNotIn('binding_diagnostic', receipt)
        self.assertNotIn(NOTE, json.dumps(receipt))

    def test_agy_parser_diagnosis_is_written_to_the_receipt(self):
        task = {'task_id': TASK, 'run_id': RUN,
                'task_binding': {'contract_digest': CONTRACT},
                'developer': {'provider_profile': 'codex'}}
        review = _review_text([_differing('contract')], actor='AGY')
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_agy_review(
                base._agy_cli_reply(review), task=task, head=HEAD, version=1)
        path = review_dispatch._write_refusal_receipt(
            store=self.store, task_id=self.task_id, pr_number=42, head=HEAD, version=1,
            reviewer_task='reviewer-a', reason=raised.exception.review_failure_reason,
            excerpt_key='label', excerpt_val=review_dispatch.REVIEW_OUTPUT_ABSENT,
            binding_diagnostic=raised.exception.review_binding_diagnostic)
        text = Path(path).read_text(encoding='utf-8')
        self.assertEqual(
            json.loads(text)['binding_diagnostic'],
            _envelope(_expected(present=True, prefix=1, well_formed=1,
                                differs=('contract',))))
        self.assertNotIn(WRONG['contract'], text)
        self.assertNotIn(NOTE, text)


class _FakeStore:
    def __init__(self, root, record):
        self.root = Path(root)
        self.record = record

    def get(self, _task_id):
        return self.record

    def compare_and_update(self, _task_id, *, expected, **changes):
        self.record = dict(self.record, **changes)
        return self.record


class ReceiptCompatibilityTests(unittest.TestCase):
    """A receipt written before this change, or with the diagnosis, is read as before."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.receipt_dir = self.root / 'review-refusals'
        self.receipt_dir.mkdir(mode=0o700)
        self.store = _FakeStore(self.root / 'tasks', {'task_id': TASK})
        self.claim = {
            'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD, 'version': 1,
            'state': 'UNKNOWN', 'reviewer_task': 'reviewer-1',
            'failure_reason': 'REVIEW_BINDING_LINE_MISSING'}

    def _write(self, **extra):
        record = {
            'task_id': TASK, 'pr': 17, 'head': HEAD, 'version': 1,
            'reviewer_task': 'reviewer-1',
            'failure_reason': 'REVIEW_BINDING_LINE_MISSING',
            'recorded_at': '2026-11-21T00:00:00Z', 'not_a_verdict': True,
            'label': review_dispatch.REVIEW_OUTPUT_ABSENT,
            'contract_digest': CONTRACT}
        record.update(extra)
        path = self.receipt_dir / f'{TASK}-{HEAD}-1.json'
        path.write_text(json.dumps(record), encoding='utf-8')
        path.chmod(0o600)
        return path

    def test_an_old_format_receipt_is_still_read(self):
        self._write()
        record = review_dispatch.read_refusal_receipt(
            store=self.store, task_id=TASK, claim=self.claim)
        self.assertIsNotNone(record)
        self.assertNotIn('binding_diagnostic', record)

    def test_a_receipt_with_the_diagnosis_is_read_and_marked_once(self):
        path = self._write(binding_diagnostic=_expected(
            present=True, prefix=1, well_formed=1, differs=('head',)))
        record = review_dispatch.read_refusal_receipt(
            store=self.store, task_id=TASK, claim=self.claim)
        self.assertEqual(record['binding_diagnostic']['differs'], ['head'])
        self.assertTrue(review_dispatch.mark_refusal_rerun(
            store=self.store, task_id=TASK, claim=self.claim,
            contract_digest=CONTRACT, rerun_version=2))
        marked = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(marked['rerun']['version'], 2)
        self.assertEqual(marked['binding_diagnostic']['differs'], ['head'])
        self.assertFalse(review_dispatch.mark_refusal_rerun(
            store=self.store, task_id=TASK, claim=self.claim,
            contract_digest=CONTRACT, rerun_version=3))

    def test_a_3188_receipt_without_envelope_keys_is_still_read(self):
        old = {'binding_line_present': True, 'prefix_lines': 1,
               'well_formed_lines': 1, 'differs': ['head']}
        self._write(binding_diagnostic=old)
        record = review_dispatch.read_refusal_receipt(
            store=self.store, task_id=TASK, claim=self.claim)
        self.assertEqual(record['binding_diagnostic'], old)

    def test_the_old_format_receipt_still_allows_the_automatic_re_run(self):
        self._write()
        record = {
            'task_id': TASK, 'run_id': RUN, 'record_sha256': 'r' * 64,
            'task_binding': {'contract_digest': CONTRACT},
            'review_dispatch_claim': [self.claim]}
        store = _FakeStore(self.root / 'tasks', record)
        d6 = {'result_head': HEAD}
        pr = {'number': 17, 'head': {'sha': HEAD}}
        version, code = task_advance._review_refusal_rerun(
            record, self.claim, d6, pr, store, lambda _path: [])
        self.assertEqual((version, code), (2, None))


if __name__ == '__main__':
    unittest.main()
