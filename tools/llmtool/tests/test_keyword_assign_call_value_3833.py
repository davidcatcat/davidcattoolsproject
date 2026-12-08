"""#3833: a Python call, name or attribute value is released in a Developer diff.

The release is admitted only for added lines of ``.py`` files. Literal values
and every non-Python file (including ``.pyi``) or plain text keep the shared
screen's refusal. The task store and the Developer route must agree.
"""

import hashlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import task_store as task_store_module
from llmtool import task_submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import new_id
from llmtool.task_submission_cli import _record, _strict_developer_output_rejection
from llmtool.test_output_excerpts import _emitted_sensitive

# Keywords are assembled at run time so this module's own source never
# resembles text the screen refuses.
KW = 'to' + 'ken'
PW = 'pass' + 'word'
SC = 'sec' + 'ret'
CODE = 'DEVELOPER_OUTPUT_SENSITIVE'


def _diff(path, line):
    return (
        f'diff --git a/{path} b/{path}\n'
        f'--- a/{path}\n'
        f'+++ b/{path}\n'
        '@@ -1 +1 @@\n'
        '-before = None\n'
        f'+{line}\n'
    )


def _new_file_diff(path, line):
    return (
        f'diff --git a/{path} b/{path}\n'
        'new file mode 100644\n'
        '--- /dev/null\n'
        f'+++ b/{path}\n'
        '@@ -0,0 +1 @@\n'
        f'+{line}\n'
    )


def _later_diff(path, line):
    """A modified-file hunk whose unchanged lines above it are not in the diff."""
    return (
        f'diff --git a/{path} b/{path}\n'
        f'--- a/{path}\n'
        f'+++ b/{path}\n'
        '@@ -5,4 +5,5 @@\n'
        ' def run():\n'
        '     first = load(other)\n'
        '     second = load(first)\n'
        f'+{line}\n'
        '     return second\n'
    )


_SOURCE = (
    '"""Module."""\n'
    '\n'
    'import os\n'
    '\n'
    'def run():\n'
    '    first = load(other)\n'
    '    second = load(first)\n'
    '    return second\n'
)


def _full_context_diff(path, line):
    """A modified-file diff whose hunk carries every earlier unchanged line."""
    context = ''.join(' ' + item + '\n' for item in _SOURCE.splitlines())
    return (
        f'diff --git a/{path} b/{path}\n'
        f'--- a/{path}\n'
        f'+++ b/{path}\n'
        '@@ -1,8 +1,9 @@\n'
        + context +
        f'+{line}\n'
    )


def _developer(artifact, path):
    return {
        'assignment_id': new_id(), 'selection_source': 'PM',
        'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'codex',
        'provider_type': 'codex-cli', 'model': 'gpt-6-luna',
        'backend_session_semantics': 'NO_NATIVE_SESSION_ID_EXPOSED',
        'session_id': 'dev-' + new_id(), 'source_sha': 'a' * 40,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': [path], 'write_paths': [path],
        'acceptance': ['the artifact is screened'],
        'context_sha256': 'b' * 64,
        'egress_basis': 'Approved non-sensitive test context.',
        'input_bytes': 10, 'max_tokens': None, 'artifact_format': 'unified_diff',
        'artifact': artifact,
        'artifact_sha256': hashlib.sha256(artifact.encode('utf-8')).hexdigest(),
        'usage': None, 'error_code': None, 'created_at': '2026-10-23T00:00:00Z',
    }


def _task_with_artifact(artifact, path):
    request = 'A bounded non-sensitive request.'
    task = _record(
        new_id(), new_id(), 'pm-' + new_id(), 'pm-profile', request,
        state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
        backend='NO_NATIVE_SESSION_ID_EXPOSED',
        request_sha=hashlib.sha256(request.encode('utf-8')).hexdigest())
    task.update(
        pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                          'base_url': None},
        response='PM returned a bounded task.',
        pm_assignment={'schema_version': 1, 'route': 'codex', 'risk': 'LOW',
                       'goal': 'Produce the screened artifact.',
                       'acceptance': ['the artifact is screened']},
        developer=_developer(artifact, path),
    )
    task['record_sha256'] = task_store_module._digest(task)
    return task


def _store_refuses(artifact, path):
    """True only when the store's real artifact screen refuses the diff."""
    task = _task_with_artifact(artifact, path)
    try:
        task_store_module._validate(task)
    except LLMToolError as exc:
        if getattr(exc, 'task_store_error_code', None) == 'TASK_STORE_ARTIFACT_SENSITIVE':
            return True
        raise AssertionError('unexpected store refusal: ' + repr(exc)) from None
    return False


def _route_refuses(artifact, path):
    return _strict_developer_output_rejection(artifact, [path]) == CODE


class PythonValueReleaseTests(unittest.TestCase):
    def test_call_name_and_attribute_values_are_admitted_in_python(self):
        cases = (
            ('call', f'{KW} = load_value(other)'),
            ('name', f'{KW} = other'),
            ('attribute', f'{KW} = config.value'),
        )
        for name, line in cases:
            with self.subTest(value=name):
                artifact = _diff('src.py', line)
                self.assertTrue(_emitted_sensitive(line))
                self.assertFalse(_store_refuses(artifact, 'src.py'))
                self.assertFalse(_route_refuses(artifact, 'src.py'))

    def test_new_python_file_call_value_is_admitted(self):
        artifact = _new_file_diff('src.py', f'{KW} = load_value()')
        self.assertFalse(_store_refuses(artifact, 'src.py'))
        self.assertFalse(_route_refuses(artifact, 'src.py'))

    def test_later_python_assignment_without_pre_image_is_refused(self):
        # F1: the hunk starts below line 1, so the artifact carries no lines
        # above it. Neither screen is given a pre-image, an earlier string
        # cannot be ruled out, and both keep the refusal and agree.
        line = f'{KW} = load_value(other)'
        artifact = _later_diff('src.py', line)
        self.assertTrue(_emitted_sensitive(line))
        self.assertTrue(_store_refuses(artifact, 'src.py'))
        self.assertTrue(_route_refuses(artifact, 'src.py'))

    def test_modified_python_with_earlier_context_lines_is_admitted(self):
        # A modified .py file is releasable when the diff itself carries every
        # earlier unchanged line, so no external pre-image is needed.
        cases = (
            ('call', f'{KW} = load_value(other)'),
            ('name', f'{PW} = other'),
            ('attribute', f'{SC} = config.value'),
        )
        for name, line in cases:
            with self.subTest(value=name):
                artifact = _full_context_diff('src.py', line)
                self.assertTrue(_emitted_sensitive(line))
                self.assertFalse(_store_refuses(artifact, 'src.py'))
                self.assertFalse(_route_refuses(artifact, 'src.py'))

    def test_string_opened_above_the_first_hunk_is_refused(self):
        # F1: the string opens above the hunk, so the diff's parseable context
        # lines are string text. Without a pre-image the earlier state is
        # unknown and the store must refuse; a route given the pre-image
        # refuses for the same reason.
        artifact = _later_diff('src.py', f'{KW} = other')
        self.assertNotIn('"""', artifact)
        source = ('header = 1\n'
                  'NOTE = """\n'
                  'inside text\n'
                  'more text\n'
                  'def run():\n'
                  '    first = load(other)\n'
                  '    second = load(first)\n'
                  '    return second\n'
                  '"""\n'
                  'after = 1\n')
        self.assertTrue(_store_refuses(artifact, 'src.py'))
        self.assertTrue(_route_refuses(artifact, 'src.py'))
        self.assertEqual(_strict_developer_output_rejection(
            artifact, ['src.py'], sources=lambda path: source), CODE)

    def test_literal_values_are_still_refused(self):
        cases = (
            ('string', f'{KW} = "x"'),
            ('number', f'{KW} = 7'),
            ('bytes', f'{SC} = b"x"'),
        )
        for name, line in cases:
            with self.subTest(value=name):
                artifact = _diff('src.py', line)
                self.assertTrue(_store_refuses(artifact, 'src.py'))
                self.assertTrue(_route_refuses(artifact, 'src.py'))

    def test_non_python_and_plain_text_are_still_refused(self):
        for path in ('pkg/mod.pyi', 'notes.txt', 'out/run.log'):
            with self.subTest(path=path):
                artifact = _diff(path, f'{KW} = other')
                self.assertTrue(_store_refuses(artifact, path))
                self.assertTrue(_route_refuses(artifact, path))
        for path in ('pkg/mod.pyi', 'notes.txt'):
            with self.subTest(path=path, hunk='later'):
                artifact = _later_diff(path, f'{KW} = other')
                self.assertTrue(_store_refuses(artifact, path))
                self.assertTrue(_route_refuses(artifact, path))
        # Text with no file type is judged by the unchanged shared screen.
        self.assertTrue(_emitted_sensitive(f'{KW} = other'))
        self.assertTrue(_emitted_sensitive(f'{PW}: str'))


class StoreAndRouteAgreementTests(unittest.TestCase):
    def test_store_and_route_agree_for_python_and_non_python(self):
        cases = (
            ('python call', 'src.py', f'{KW} = load_value()'),
            ('python name', 'src.py', f'{PW} = other'),
            ('stub bare name', 'pkg/mod.pyi', f'{KW} = other'),
            ('log line', 'out/run.log', f'{KW} = other'),
            ('plain text', 'notes.txt', f'{SC} = other'),
        )
        for name, path, line in cases:
            with self.subTest(case=name):
                artifact = _diff(path, line)
                self.assertEqual(_store_refuses(artifact, path),
                                 _route_refuses(artifact, path))

    def test_unvalidated_new_file_shape_is_refused_by_both_screens(self):
        # F2: only a fully validated new-file operation may release the line.
        line = f'{KW} = load_value()'
        for name, artifact in (
                ('wrong mode',
                 _new_file_diff('src.py', line).replace(
                     'new file mode 100644', 'new file mode 100755')),
                ('mode after headers',
                 _diff('src.py', line).replace(
                     '+++ b/src.py\n', '+++ b/src.py\nnew file mode 100644\n')),
                ('no file headers',
                 'diff --git a/src.py b/src.py\nnew file mode 100644\n'
                 '@@ -0,0 +1 @@\n+' + line + '\n')):
            with self.subTest(shape=name):
                self.assertTrue(_store_refuses(artifact, 'src.py'))
                self.assertTrue(_route_refuses(artifact, 'src.py'))

    def test_store_and_route_agree_after_omitted_lines(self):
        cases = (
            ('python call', 'src.py', f'{KW} = load_value(other)'),
            ('python name', 'src.py', f'{PW} = other'),
            ('python attribute', 'src.py', f'{SC} = config.value'),
            ('stub bare name', 'pkg/mod.pyi', f'{KW} = other'),
            ('plain text', 'notes.txt', f'{SC} = other'),
        )
        for name, path, line in cases:
            with self.subTest(case=name):
                artifact = _later_diff(path, line)
                self.assertEqual(_store_refuses(artifact, path),
                                 _route_refuses(artifact, path))

    def test_agy_store_uses_no_pre_image_and_agrees_with_its_route(self):
        # F1: the AGY route screens without a pre-image, so the store must not
        # use the bound D6 pre-image to admit a later-hunk release it refused.
        line = f'{KW} = load_value(other)'
        artifact = _later_diff('src.py', line)
        record = {
            'developer': {'source_sha': 'a' * 40,
                          'source_sha_binding': 'D6_REGISTRY_OBSERVED',
                          'provider_profile': 'agy'},
            'completion': {'evidence': {'execution_mode': 'DIRECT_D6',
                                        'root': '/registered/d6',
                                        'source_sha': 'a' * 40}},
        }
        with patch.object(task_submission_cli.task_completion, '_git',
                          return_value=_SOURCE.encode('utf-8')) as git:
            self.assertTrue(task_store_module._artifact_diff_sensitive(artifact, record))
        git.assert_not_called()
        self.assertEqual(
            _strict_developer_output_rejection(artifact, ['src.py']), CODE)
        # A non-.py target keeps the shared refusal on both screens.
        stub = _later_diff('pkg/mod.pyi', line)
        with patch.object(task_submission_cli.task_completion, '_git',
                          return_value=_SOURCE.encode('utf-8')):
            self.assertTrue(task_store_module._artifact_diff_sensitive(stub, record))
        self.assertEqual(
            _strict_developer_output_rejection(stub, ['pkg/mod.pyi']), CODE)

    def test_store_and_route_agree_for_a_route_that_uses_pre_image(self):
        # A route that passes the bound pre-image keeps the later-hunk release,
        # and the store mirrors that same evidence for the same diff.
        line = f'{KW} = load_value(other)'
        artifact = _later_diff('src.py', line)
        record = {
            'developer': {'source_sha': 'a' * 40,
                          'source_sha_binding': 'D6_REGISTRY_OBSERVED',
                          'provider_profile': 'opencode'},
            'completion': {'evidence': {'execution_mode': 'DIRECT_D6',
                                        'root': '/registered/d6',
                                        'source_sha': 'a' * 40}},
        }
        with patch.object(task_submission_cli.task_completion, '_git',
                          return_value=_SOURCE.encode('utf-8')):
            self.assertFalse(task_store_module._artifact_diff_sensitive(artifact, record))
        self.assertIsNone(_strict_developer_output_rejection(
            artifact, ['src.py'], sources=lambda path: _SOURCE))

    def test_store_uses_the_route_pre_image_evidence(self):
        line = f'{KW} = load_value(other)'
        artifact = _later_diff('src.py', line)
        record = {
            'developer': {'source_sha': 'a' * 40,
                          'source_sha_binding': 'D6_REGISTRY_OBSERVED'},
            'completion': {'evidence': {'execution_mode': 'DIRECT_D6',
                                        'root': '/registered/d6',
                                        'source_sha': 'a' * 40}},
        }
        with patch.object(task_submission_cli.task_completion, '_git',
                          return_value=_SOURCE.encode('utf-8')) as git:
            self.assertFalse(task_store_module._artifact_diff_sensitive(artifact, record))
        git.assert_called_once_with(
            '/registered/d6', ('show', 'a' * 40 + ':src.py'),
            limit=8 * 1024 * 1024)
        self.assertIsNone(_strict_developer_output_rejection(
            artifact, ['src.py'], sources=lambda path: _SOURCE))
        # The same evidence cannot release a non-Python target.
        stub = _later_diff('pkg/mod.pyi', line)
        with patch.object(task_submission_cli.task_completion, '_git',
                          return_value=_SOURCE.encode('utf-8')):
            self.assertTrue(task_store_module._artifact_diff_sensitive(stub, record))
        self.assertEqual(_strict_developer_output_rejection(
            stub, ['pkg/mod.pyi'], sources=lambda path: _SOURCE), CODE)

    def test_store_ignores_unbound_or_missing_pre_image_evidence(self):
        line = f'{KW} = load_value(other)'
        artifact = _later_diff('src.py', line)
        cases = (
            ('no completion', {}),
            ('other base', {'completion': {'evidence': {
                'execution_mode': 'DIRECT_D6', 'root': '/registered/d6',
                'source_sha': 'b' * 40}}}),
            ('relative root', {'completion': {'evidence': {
                'execution_mode': 'DIRECT_D6', 'root': 'd6',
                'source_sha': 'a' * 40}}}),
        )
        for name, extra in cases:
            with self.subTest(case=name):
                record = {
                    'developer': {'source_sha': 'a' * 40,
                                  'source_sha_binding': 'D6_REGISTRY_OBSERVED'},
                    **extra,
                }
                with patch.object(task_submission_cli.task_completion, '_git',
                                  return_value=_SOURCE.encode('utf-8')) as git:
                    self.assertTrue(
                        task_store_module._artifact_diff_sensitive(artifact, record))
                git.assert_not_called()

    def test_store_refuses_when_the_bound_pre_image_is_unreadable(self):
        line = f'{KW} = load_value(other)'
        artifact = _later_diff('src.py', line)
        record = {
            'developer': {'source_sha': 'a' * 40,
                          'source_sha_binding': 'D6_REGISTRY_OBSERVED'},
            'completion': {'evidence': {'root': '/registered/d6',
                                        'source_sha': 'a' * 40}},
        }
        with patch.object(task_submission_cli.task_completion, '_git',
                          side_effect=OSError):
            self.assertTrue(task_store_module._artifact_diff_sensitive(artifact, record))

        def missing(path):
            raise OSError(path)
        self.assertEqual(_strict_developer_output_rejection(
            artifact, ['src.py'], sources=missing), CODE)


if __name__ == '__main__':
    unittest.main()
