"""#2793 (A13.4 section 5): helper scripts are found through the resource locator.

Covers the four lookups: review dispatch D6 create, D6 bind and Claude dispatch,
and High Debug D6 create, plus the High Debug command path around that create.
No helper script and no provider is ever run.
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from llmtool import high_debug, review_dispatch
from llmtool.errors import LLMToolError
from llmtool.resource_locator import AMBIGUOUS_RESOURCE_CODE, ResourceLocatorError

import test_high_debug_reservation as reservation


LIFECYCLE = 'd6_worktree_lifecycle.py'
BRIDGE = 'claude_bg_dispatch.py'
SESSION = 'synthetic-session'
MODEL = 'synthetic-model'
RECEIPT = json.dumps({'result': 'DELIVERED', 'actual_session_id': SESSION}).encode('utf-8')


def _review_create():
    return review_dispatch._create_d6(
        task_id='reviewer-1', base_sha='a' * 40, repo_root='/repo',
        executor_task='executor', github_login='synthetic-login')


def _review_bind():
    return review_dispatch._bind_d6('reviewer-1', SESSION, '/repo')


def _review_send():
    with patch.object(review_dispatch, '_admit_review_model', return_value=MODEL):
        return review_dispatch._dispatch(
            task_id='reviewer-1', prompt='review prompt', repo_root='/repo',
            env={'PATH': '/usr/bin'}, model=MODEL)


def _debug_create():
    return high_debug._create_d6(
        task_id='debug-1', base_sha='a' * 40, repo_root='/repo',
        executor_task='executor', agent_id='synthetic-agent')


# (site name, module that looks the script up, script name, call, timeout)
SITES = (
    ('review_create', review_dispatch, LIFECYCLE, _review_create, 180),
    ('review_bind', review_dispatch, LIFECYCLE, _review_bind, 120),
    ('review_dispatch', review_dispatch, BRIDGE, _review_send, 660),
    ('debug_create', high_debug, LIFECYCLE, _debug_create, 180),
)


def _succeeded(*_args, **_kwargs):
    # One reply that every site accepts: a bridge receipt, or a D6 root line.
    return SimpleNamespace(returncode=0, stdout=RECEIPT, stderr=b'')


def _debug_succeeded(*_args, **_kwargs):
    return SimpleNamespace(returncode=0, stdout=b'root=/synthetic/d6', stderr=b'')


def _runner(site):
    return _debug_succeeded if site == 'debug_create' else _succeeded


class SourceLayoutTests(unittest.TestCase):
    def test_each_site_runs_the_existing_source_path(self):
        for site, module, name, call, timeout in SITES:
            with self.subTest(site=site):
                expected = Path(module.__file__).resolve().parents[1] / 'scripts' / name
                with patch.object(subprocess, 'run', side_effect=_runner(site)) as run:
                    call()
                run.assert_called_once()
                argv = run.call_args.args[0]
                self.assertEqual(argv[:3], [sys.executable, '-B', str(expected)])
                self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)
                self.assertEqual(run.call_args.kwargs['timeout'], timeout)


class LayoutCase(unittest.TestCase):
    """A synthetic module location with its own source and package script dirs."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()

    def layout(self, label, module, name, *, source=None, package=None):
        root = self.base / label
        package_root = root / 'llmtool'
        package_root.mkdir(parents=True)
        paths = (root / 'scripts' / name, package_root / 'scripts' / name)
        for path, text in zip(paths, (source, package)):
            if text is not None:
                path.parent.mkdir()
                path.write_text(text, encoding='utf-8')
        fake = package_root / Path(module.__file__).name
        patcher = patch.object(module, '__file__', str(fake))
        patcher.start()
        self.addCleanup(patcher.stop)
        return paths


class InstalledLayoutTests(LayoutCase):
    def test_package_data_is_used_when_the_source_copy_is_absent(self):
        for site, module, name, call, _timeout in SITES:
            with self.subTest(site=site):
                _, packaged = self.layout(site, module, name, package='# packaged\n')
                with patch.object(subprocess, 'run', side_effect=_runner(site)) as run:
                    call()
                self.assertEqual(run.call_args.args[0][2], str(packaged))

    def test_identical_copies_resolve_to_the_source_layout_first(self):
        for site, module, name, call, _timeout in SITES:
            with self.subTest(site=site):
                source, _ = self.layout(site, module, name,
                                        source='# same\n', package='# same\n')
                with patch.object(subprocess, 'run', side_effect=_runner(site)) as run:
                    call()
                self.assertEqual(run.call_args.args[0][2], str(source))


class RefusalCase(LayoutCase):
    def refused(self, site, error_type, **copies):
        """Return the error one site raises; no process may be started."""
        _, module, name, call, _ = next(item for item in SITES if item[0] == site)
        self.layout(site, module, name, **copies)
        with patch.object(subprocess, 'run') as run, self.assertRaises(error_type) as caught:
            call()
        run.assert_not_called()
        return caught.exception


class MissingScriptTests(RefusalCase):
    def test_review_create_keeps_its_d6_failure_code(self):
        error = self.refused('review_create', LLMToolError)
        self.assertEqual(error.review_dispatch_code, 'REVIEWER_D6_CREATE_FAILED')
        self.assertEqual(error.review_failure_reason, 'REVIEWER_D6_CREATE_FAILED')

    def test_review_bind_keeps_its_bind_failure_code(self):
        error = self.refused('review_bind', RuntimeError)
        self.assertEqual(error.args, ('REVIEWER_SESSION_BIND_FAILED',))
        self.assertEqual(review_dispatch._bind_failure_reason(error),
                         'REVIEWER_SESSION_BIND_FAILED')

    def test_review_dispatch_keeps_its_code_and_is_not_a_provider_failure(self):
        error = self.refused('review_dispatch', RuntimeError)
        self.assertEqual(error.args, ('REVIEWER_DISPATCH_UNKNOWN',))
        # The dispatcher marks the Reviewer started before it calls this site.
        self.assertEqual(
            review_dispatch._unknown_claim_reason(error, reviewer_started=True),
            'REVIEWER_NOT_STARTED')

    def test_debug_create_keeps_its_d6_failure_code(self):
        error = self.refused('debug_create', LLMToolError)
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_D6_CREATE_FAILED')


class AmbiguousScriptTests(RefusalCase):
    COPIES = {'source': '# source copy\n', 'package': '# different packaged copy\n'}

    def test_review_create_refuses_as_ambiguous(self):
        error = self.refused('review_create', LLMToolError, **self.COPIES)
        self.assertEqual(error.review_dispatch_code, AMBIGUOUS_RESOURCE_CODE)
        self.assertEqual(error.review_failure_reason, 'REVIEWER_D6_CREATE_FAILED')

    def test_review_bind_refuses_as_ambiguous_and_stays_a_failed_bind(self):
        error = self.refused('review_bind', LLMToolError, **self.COPIES)
        self.assertEqual(error.review_dispatch_code, AMBIGUOUS_RESOURCE_CODE)
        self.assertEqual(review_dispatch._bind_failure_reason(error),
                         'REVIEWER_SESSION_BIND_FAILED')

    def test_review_dispatch_refuses_as_ambiguous(self):
        error = self.refused('review_dispatch', LLMToolError, **self.COPIES)
        self.assertEqual(error.review_dispatch_code, AMBIGUOUS_RESOURCE_CODE)
        self.assertEqual(
            review_dispatch._unknown_claim_reason(error, reviewer_started=True),
            'REVIEWER_NOT_STARTED')

    def test_debug_create_refuses_as_ambiguous(self):
        error = self.refused('debug_create', LLMToolError, **self.COPIES)
        self.assertEqual(error.high_debug_code, AMBIGUOUS_RESOURCE_CODE)

    def test_debug_lookup_raises_the_locator_ambiguous_code(self):
        self.layout('lookup', high_debug, LIFECYCLE, **self.COPIES)
        with self.assertRaises(ResourceLocatorError) as caught:
            high_debug._lifecycle_script()
        self.assertEqual(caught.exception.code, AMBIGUOUS_RESOURCE_CODE)


class DebugCommandPathTests(reservation.ReservationCase):
    """The refusal a caller of the whole High Debug command sees from D6 create."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        reservation.setUpModule()
        cls.addClassCleanup(reservation.tearDownModule)

    def create_with(self, **copies):
        """The real _create_d6, looking its script up in a synthetic layout."""
        root = self.base / 'layout'
        package_root = root / 'llmtool'
        package_root.mkdir(parents=True)
        directories = {'source': root / 'scripts', 'package': package_root / 'scripts'}
        for label, text in copies.items():
            directories[label].mkdir()
            (directories[label] / LIFECYCLE).write_text(text, encoding='utf-8')
        fake = str(package_root / 'high_debug.py')
        real = high_debug._create_d6

        def create(**kwargs):
            with patch.object(high_debug, '__file__', fake):
                return real(**kwargs)
        return create

    def test_ambiguous_script_keeps_its_refusal_through_the_command(self):
        create = self.create_with(**AmbiguousScriptTests.COPIES)
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                task_id, runner = self.task(True), Mock()
                code, _ = self.debug(task_id, runner, create=create, fallback=fallback)
                self.assertEqual(code, AMBIGUOUS_RESOURCE_CODE)
                self.assertEqual(self.last_error.high_debug_detail, 'reservation=RESERVED')
                self.assertEqual(self.statuses(task_id), ['RESERVED'])
                runner.assert_not_called()

    def test_missing_script_keeps_the_d6_failure_through_the_command(self):
        task_id, runner = self.create_fails(self.create_with())
        self.assertEqual(self.last_error.high_debug_detail, 'reservation=RESERVED')
        self.assertEqual(self.statuses(task_id), ['RESERVED'])
        runner.assert_not_called()


if __name__ == '__main__':
    unittest.main()
