"""#3840: an expired or invalid Claude login holds the Claude Developer worker.

A Claude CLI error result whose structured API error status is 401 or 403 is
BLOCKED CLAUDE_AUTH_REFUSED (never from reply or stderr text). The quota
observation records a fixed auth hold for claude-developer; every new Claude
Developer dispatch is refused before launch until a recovery is recorded
through the existing worker recovery command. A start that failed this way is
account-side, so it never uses up a retry-start attempt. The store records the
refusal's own event time (developer.auth_refused_at) once, with the refusal;
a recovery covers the refusal only when it is observed strictly after it, and
later unrelated writes of the Task never change that.

What runs for real: the ClaudeRoute parser, run_route with a fake CLI process
in a temporary Git D6, run_task_claude_delegate, the quota observation wrapper,
worker_availability.observe / quota_refusal / record_owner_recovery and a real
TaskStore in a temporary directory. Injected: the D6 binding, the route
configuration and profile, the write boundary, the Owner policy decision, the
role-card prefix and the GitHub comment read of the recovery.

Test data rule (Owner #763 A): no password-, API-key-, token- or other
credential-shaped string appears. Provider text is a plain marker word that
must never be stored or printed. No screen function is touched. Every file is
written inside a temporary directory (the route setting path included).
"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import start_failure
from llmtool import task_completion
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool import worker_availability as wa
from llmtool import worker_dispatch
from llmtool.developer_routes import RouteError, run_route
from llmtool.developer_routes import claude as claude_module
from llmtool.errors import LLMToolError
from llmtool.task_store import (TaskStore, WORKER_AVAILABILITY_MAX_AGE_DAYS,
                                WORKER_AVAILABILITY_NAME)

try:
    import review_trust_fixture
    import worker_policy_fixture
    import test_status_failed_retry_start_3232 as status_pure
    import test_task_retry_start as wired
except ImportError:
    from tests import review_trust_fixture
    from tests import worker_policy_fixture
    from tests import test_status_failed_retry_start_3232 as status_pure
    from tests import test_task_retry_start as wired


_SESSION = '12345678-1234-4234-8234-123456789abc'
_OWNER_REF = ('https://github.com/davidcatcat/davidcattoolsproject/'
              'issues/289#issuecomment-1234567890')
_MODEL = 'claude-test-1'
_ACCEPTANCE = ['the requested changes are complete']
_REPLY_MARKER = 'LOGIN-REPLY-MARKER'
_STDERR_MARKER = 'LOGIN-STDERR-MARKER'
_DROP = object()
_AUTH = start_failure.AUTH_REFUSAL_CODE
_HOLD = start_failure.AUTH_HOLD_REFUSAL_CODE
_WORKER = 'claude-developer'
_SLUG = 'davidcatcat/davidcattoolsproject'
_RELAY_URL = f'https://github.com/{_SLUG}/issues/3840#issuecomment-7000000001'
_MARKER_LINE = '<!-- activity: type=pm_progress actor=PM target=Owner status=ANSWERED -->'
_ALLOWED = worker_dispatch.PolicyDecision(
    _WORKER, True, 'OWNER_POLICY_ALLOWED', hashlib.sha256(b'policy fixture').hexdigest())
_FMT = '%Y-%m-%dT%H:%M:%SZ'


def setUpModule():
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


def _stamp(value):
    return value.astimezone(timezone.utc).strftime(_FMT)


def _parse(value):
    return datetime.strptime(value, _FMT).replace(tzinfo=timezone.utc)


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _cli(**fields):
    """A Claude CLI JSON result; a field set to _DROP is omitted."""
    obj = {'type': 'result', 'subtype': 'success', 'is_error': False,
           'session_id': _SESSION, 'result': f'Provider reply {_REPLY_MARKER}.',
           'num_turns': 3, 'duration_ms': 4321, 'permission_denials': [],
           'usage': {'input_tokens': 3, 'output_tokens': 2},
           'modelUsage': {_MODEL: {'outputTokens': 2}}}
    obj.update(fields)
    return json.dumps({key: value for key, value in obj.items()
                       if value is not _DROP}).encode('utf-8')


def _error_cli(status=401, **fields):
    """The CLI result of a run the provider refused at once (one turn, an error)."""
    values = dict(is_error=True, api_error_status=status, num_turns=1, duration_ms=900,
                  result=f'Login refused {_REPLY_MARKER}.')
    values.update(fields)
    return _cli(**values)


def _process(code, stdout=b'', stderr=b'', *, write=None, content='after\n'):
    """The fake Claude CLI process run_route starts (argv, cwd, env, timeout)."""
    def run(_argv, cwd, _env, _timeout):
        if write is not None:
            (Path(cwd) / write).write_text(content)
        return code, stdout, stderr
    run.last_cleanup_status = 'CONFIRMED'
    return run


def _auth_process(status=401):
    return _process(1, _error_cli(status), f'{_STDERR_MARKER}\n'.encode())


class _Boundary:
    policy = 'a' * 64

    def prepare(self, _root, _paths, _state_dirs=()):
        return (), self.policy

    def verify(self, _root, _paths, _state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': self.policy}


class _Dispatch:
    """worker_dispatch for the delegate only: evaluate allows, all else is real."""

    def __getattr__(self, name):
        return getattr(worker_dispatch, name)

    @staticmethod
    def evaluate(*_args, **_kwargs):
        return SimpleNamespace(allowed=True, reason_code='OWNER_ASSIGNMENT_MATCHED')


class _Shutil:
    def __getattr__(self, name):
        return getattr(shutil, name)

    @staticmethod
    def which(_name):
        return '/fake/bin/claude'


def _git(root, *args):
    git = shutil.which('git') or '/usr/bin/git'
    subprocess.run([git, '-C', str(root), '-c', 'user.name=Test',
                    '-c', 'user.email=test@example.invalid',
                    '-c', 'commit.gpgsign=false', *args],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _comment(created_at):
    return {'html_url': _RELAY_URL,
            'issue_url': f'https://api.github.com/repos/{_SLUG}/issues/3840',
            'created_at': created_at, 'updated_at': created_at,
            'body': f'{_MARKER_LINE}\nThe {_WORKER} login was renewed.'}


def _success_record():
    """A stored-shape Claude Developer result that classifies AVAILABLE (an ordinary PASS)."""
    return {'task_id': '7' * 32, 'developer': {
        'assignment_id': '6' * 32, 'provider_profile': 'claude', 'state': 'BLOCKED',
        'error_code': None, 'usage': {'total_tokens': 5}, 'artifact': None,
        'execution': {'status': 'DONE', 'usage_source': 'CLI_REPORTED',
                      'provider_evidence': {'basis': 'CLI_USAGE', 'accepted': True}}}}


_REFUSED_AT = start_failure.AUTH_REFUSED_AT


def _refused_at(record):
    """The refusal's immutable event time, as the store recorded it."""
    return record['developer'][_REFUSED_AT]


class _ShiftedStore:
    """The real store; only the Task reads of one refused Task are injected.

    ``shift`` moves that record's refusal event time (``auth_refused_at``, as
    if it was recorded that much earlier or later). ``hide_first_scan`` leaves
    it out of the first ``task_ids`` read only (as if it was recorded right
    after that read). ``also`` shifts more refused Tasks the same way (Task ID
    to shift). Every observation read and write goes to the real store.
    """

    def __init__(self, store, task_id, shift, *, hide_first_scan=False, also=None):
        self._store = store
        self._task_id = task_id
        self._shifts = dict(also or {}, **{task_id: shift})
        self._hide = hide_first_scan

    def __getattr__(self, name):
        return getattr(self._store, name)

    def task_ids(self):
        ids = self._store.task_ids()
        if self._hide:
            self._hide = False
            return [task_id for task_id in ids if task_id != self._task_id]
        return ids

    def get(self, task_id):
        record = self._store.get(task_id)
        shift = self._shifts.get(task_id)
        if shift:
            developer = dict(record['developer'], **{
                _REFUSED_AT: _stamp(_parse(_refused_at(record)) + shift)})
            record = dict(record, developer=developer)
        return record


class _Harness(unittest.TestCase):
    """A temporary store with one D6 per Task; runs the real Claude delegate."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        environment = patch.dict(os.environ, {
            'HOME': str(self.base / 'home'),
            'XDG_CONFIG_HOME': str(self.base / 'home' / '.config'),
        })
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_STATE_HOME', None)
        self.d6s = {}
        self.use_store('tasks')

    def use_store(self, name):
        """Use a new, empty store in the temporary directory."""
        self.store_root = self.base / name
        self.store = TaskStore(self.store_root)

    def sidecar(self):
        return self.store_root / WORKER_AVAILABILITY_NAME

    def quota(self):
        return self.store.get_worker_observations()[_WORKER][wa.QUOTA_LAYER]

    def task(self, number):
        """Create Task ``number`` (PM_RESPONDED) bound to its own new D6."""
        task_id = f'{number:x}' * 32
        executor = f'{number + 8:x}' * 32
        root = self.base / f'd6-{number}'
        root.mkdir()
        git = shutil.which('git') or '/usr/bin/git'
        subprocess.run([git, 'init', str(root)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (root / 'src.py').write_text('before\n')
        _git(root, 'add', 'src.py')
        _git(root, 'commit', '-m', 'initial')
        snapshot = task_completion.collect_git_snapshot(str(root))
        registration = SimpleNamespace(
            task_id=executor, trusted_agent_id=_WORKER, session_ref='session-ref',
            native_session_id=None, root=snapshot.root, common_dir=snapshot.common_dir,
            branch=snapshot.branch, source_sha=snapshot.head)
        self.d6s[task_id] = (registration, snapshot)
        request = 'Bounded Claude Task.'
        run_id = hashlib.sha256((task_id + 'run').encode()).hexdigest()[:32]
        record = cli._record(
            task_id, run_id, 'pm-' + 'e' * 32, 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        record.update(pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                                        'base_url': None},
                      response='PM accepted a bounded Claude assignment.', error_code=None,
                      pm_assignment={'schema_version': 1, 'route': 'claude', 'risk': 'LOW',
                                     'goal': 'Complete the bounded change.',
                                     'acceptance': list(_ACCEPTANCE)})
        self.store.create(record)
        return task_id

    def start(self, task_id, process, *, observe=True, started_at=None, extra=()):
        """Run the real delegate once; return (status or raised error, launches, printed).

        Not named ``run``: that would override ``unittest.TestCase.run``.
        """
        registration, snapshot = self.d6s[task_id]
        args = SimpleNamespace(
            task_id=task_id, owner_ref=_OWNER_REF, mode='direct', context_stdin=False,
            selection_source='PM', acceptance=list(_ACCEPTANCE),
            read_path=['src.py'], write_path=['src.py'],
            egress_basis='Approved non-sensitive Task context.', repair_packet=None,
            executor_task=registration.task_id)
        launches = []

        def route_runner(route, request, **kwargs):
            launches.append(request['root'])
            return run_route(route, request, runner=process, **kwargs)

        patches = [
            patch.object(cli, 'worker_dispatch', _Dispatch()),
            patch.object(cli, 'shutil', _Shutil()),
            patch.object(cli, '_delegate_d6_binding', return_value=(registration, snapshot)),
            patch.object(cli, 'load_route_config',
                         return_value={'routes': {'claude': {'denied_dirs': []}}}),
            patch.object(cli, '_claude_developer_profile',
                         return_value=(_MODEL, 'low', '/fake/claude-config')),
            patch.object(cli, 'for_platform', return_value=_Boundary()),
            patch.object(cli, '_developer_card_prefix', return_value=('', 'b' * 64)),
            patch.object(cli, '_remote_receipt_test_policy', return_value='LOCAL'),
            patch.object(cli, '_delegate_chain_gate',
                         side_effect=lambda _args, _store, _binding, claim: claim()),
            patch.object(cli, '_record_skill_delivery'),
            patch.object(cli, '_claude_committed_carry', return_value=None),
            patch.object(cli, 'run_task_direct_result_event', return_value=0),
            patch.object(task_completion, 'bind_executor_task',
                         return_value=(registration, snapshot)),
            patch.object(task_completion, 'read_d6_registration', return_value=registration),
            patch.object(claude_module.github_identity, 'ai_github_env',
                         side_effect=lambda env, _home: env),
        ]
        if started_at is not None:
            patches.append(patch.object(cli, '_timestamp', return_value=_stamp(started_at)))
        printed = io.StringIO()
        setting = self.base / 'no-route-setting.json'

        def call():
            return cli.run_task_claude_delegate(args, store=self.store,
                                                route_runner=route_runner,
                                                route_setting_path=setting)
        with contextlib.ExitStack() as stack:
            for item in (*patches, *extra):
                stack.enter_context(item)
            stack.enter_context(contextlib.redirect_stdout(printed))
            try:
                status = (cli._with_quota_observation(self.store, task_id, call)
                          if observe else call())
            except LLMToolError as exc:
                status = exc
        return status, launches, printed.getvalue()

    def assert_refused_before_launch(self, task_id, result):
        status, launches, _printed = result
        self.assertIsInstance(status, LLMToolError)
        self.assertTrue(str(status).startswith(_HOLD), str(status))
        self.assertEqual(launches, [])
        self.assertIsNone(self.store.get(task_id)['developer'])

    def recover(self, *, created_at, now=None):
        with patch.object(task_completion, '_trusted_slug', return_value=_SLUG):
            return wa.record_owner_recovery(self.store, _WORKER, _RELAY_URL, now=now,
                                            github_get=Mock(return_value=_comment(created_at)))

    def wait_after_record(self, task_id):
        """Wait (at most about two seconds) until the clock is past the refusal.

        PR 3929 F1: a recovery covers only a refusal recorded strictly before
        it, in whole seconds, and the recovery command observes at the current
        time. A test that recovers at once waits for the next second, so the
        real store and the real delegate (which checks the store's class) run.
        """
        self.wait_past(_refused_at(self.store.get(task_id)))

    def wait_past(self, stamp):
        """Wait (at most about two seconds) until the clock is past ``stamp``."""
        recorded = _parse(stamp)
        for _tick in range(25):
            if _now() > recorded:
                return
            time.sleep(0.1)
        self.fail('the clock did not pass the recorded time')


class ClaudeRouteAuthCodeTests(unittest.TestCase):
    """Acceptance 1 and 4: only the structured API error status decides."""

    def route(self):
        return claude_module.ClaudeRoute({'executable': 'claude'})

    def status_code(self, stdout, stderr=b''):
        route = self.route()
        parsed = route.parse_output(stdout, stderr, '')
        try:
            route.validate_status(parsed)
        except RouteError as exc:
            return exc.code
        return None

    def test_401_and_403_error_results_are_the_auth_code(self):
        for status in (401, 403):
            with self.subTest(status=status):
                self.assertEqual(self.status_code(_error_cli(status)), _AUTH)
        self.assertEqual(claude_module.AUTH_REFUSAL_CODE, _AUTH)

    def test_any_other_or_no_status_is_still_a_status_failure(self):
        for status in (500, 400, 404, 402, '401', 401.0, True, None, _DROP):
            with self.subTest(status=repr(status)):
                self.assertEqual(self.status_code(_error_cli(status)), 'CLAUDE_STATUS_FAILED')

    def test_reply_and_stderr_text_never_decide(self):
        # Login words in the reply or stderr, without the structured status, are no auth refusal.
        stdout = _error_cli(_DROP, result='401 403 unauthorized login expired')
        self.assertEqual(self.status_code(stdout, b'401 unauthorized\n'), 'CLAUDE_STATUS_FAILED')
        # A successful result is never a refusal, whatever status it names.
        self.assertIsNone(self.status_code(_cli(api_error_status=401)))

    def test_the_quota_fallback_is_unchanged(self):
        route = self.route()
        parsed = route.parse_output(b'not json', b'usage limit reached', '')
        with self.assertRaises(RouteError) as caught:
            route.validate_status(parsed)
        self.assertEqual(caught.exception.code, 'CLAUDE_QUOTA_EXHAUSTED')

    def test_a_structured_auth_status_wins_over_quota_words(self):
        # PR 3929 F2: quota words in the result or stderr never turn a
        # structured 401 or 403 into a quota stop; other statuses are unchanged.
        route = self.route()
        words = 'Usage limit reached; rate limit; quota'
        for status in (401, 403):
            with self.subTest(status=status):
                parsed = route.parse_output(_error_cli(status, result=words),
                                            b'usage limit reached\n', '')
                self.assertFalse(route.quota_exhausted(parsed, b'usage limit reached\n'))
                self.assertEqual(self.status_code(_error_cli(status, result=words),
                                                  b'usage limit reached\n'), _AUTH)
        for status in (429, 500, _DROP):
            with self.subTest(status=repr(status)):
                parsed = route.parse_output(_error_cli(status, result=words), b'', '')
                self.assertTrue(route.quota_exhausted(parsed, b''))
        parsed = route.parse_output(_error_cli(500), b'', '')
        self.assertTrue(route.quota_exhausted(parsed, b'usage limit reached\n'))
        self.assertFalse(route.quota_exhausted(parsed, b''))
        parsed = route.parse_output(_error_cli(429), b'', '')
        self.assertTrue(route.quota_exhausted(parsed, b''))

    def test_a_mismatched_session_is_not_evidence(self):
        route = self.route()
        parsed = route.parse_output(_error_cli(401), b'', '')
        self.assertTrue(route.provider_auth_refused(parsed))
        self.assertFalse(route.provider_auth_refused(dict(parsed, session_id='other')))
        self.assertFalse(route.provider_auth_refused({'raw': None}))


class AuthRefusalRecordTests(_Harness):
    """Acceptance 1, 4 and 5 through the real route, delegate and store."""

    def test_401_and_403_are_recorded_with_the_auth_code(self):
        for number, status in ((1, 401), (2, 403)):
            with self.subTest(status=status):
                self.use_store(f'tasks-{status}')
                task_id = self.task(number)
                result, launches, _printed = self.start(task_id, _auth_process(status),
                                                      observe=False)
                self.assertEqual(result, 1)
                self.assertEqual(len(launches), 1)
                developer = self.store.get(task_id)['developer']
                self.assertEqual((developer['state'], developer['error_code']),
                                 ('BLOCKED', _AUTH))
                self.assertEqual(developer['claude_failure_evidence'], {
                    'subtype': 'SUCCESS', 'is_error': True, 'num_turns': 1,
                    'duration_ms': 900, 'process_exit_code': 1})

    def test_auth_status_with_quota_words_is_recorded_with_the_auth_code(self):
        # PR 3929 F2 through the real run_route: the auth hold is recorded, not
        # a quota FAIL that could lapse without a recovery.
        for number, status in ((1, 401), (2, 403)):
            with self.subTest(status=status):
                self.use_store(f'tasks-quota-words-{status}')
                task_id = self.task(number)
                process = _process(1, _error_cli(status, result='Usage limit reached.'),
                                   b'usage limit reached\n')
                result, _launches, _printed = self.start(task_id, process)
                self.assertEqual(result, 1)
                developer = self.store.get(task_id)['developer']
                self.assertEqual(developer['error_code'], _AUTH)
                self.assertIsNone(developer.get('progress'))
                self.assertTrue(start_failure.is_auth_hold(self.quota()))
                self.assertEqual(cli._claude_auth_hold_refusal(self.store), _HOLD)

    def test_no_reply_stderr_or_secret_text_is_stored_or_printed(self):
        first = self.task(1)
        result, _launches, printed = self.start(first, _auth_process())
        self.assertEqual(result, 1)
        record = self.store.get(first)
        developer = record['developer']
        self.assertNotIn('reported', developer)
        self.assertNotIn('stderr_excerpt', developer)
        shown = io.StringIO()
        self.assertEqual(cli.run_task_show(SimpleNamespace(task_id=first), store=self.store,
                                           stdout=shown), 0)
        refused = self.start(self.task(2), _process(0, _cli(), write='src.py'))
        texts = (json.dumps(record), printed, shown.getvalue(),
                 self.sidecar().read_text(encoding='utf-8'), str(refused[0]), refused[2])
        for text in texts:
            for marker in (_REPLY_MARKER, _STDERR_MARKER, 'Login refused'):
                self.assertNotIn(marker, text)
        # The hold itself holds only fixed fields and a fixed digest.
        entry = self.quota()
        self.assertEqual(entry['evidence_sha256'],
                         start_failure.auth_hold_digest(_WORKER, entry['observed_at']))

    def test_other_status_failures_are_recorded_and_gated_as_before(self):
        for number, status in ((1, 500), (2, _DROP)):
            with self.subTest(status=repr(status)):
                self.use_store(f'tasks-{number}')
                task_id = self.task(number)
                result, _launches, _printed = self.start(
                    task_id, _process(1, _error_cli(status), f'{_STDERR_MARKER}\n'.encode()))
                self.assertEqual(result, 1)
                developer = self.store.get(task_id)['developer']
                self.assertEqual(developer['error_code'], 'CLAUDE_STATUS_FAILED')
                # Kept exactly as before: the labelled stderr tail for the PM.
                self.assertEqual(developer['stderr_excerpt'], _STDERR_MARKER)
                # No quota observation, no hold, and a new dispatch launches.
                self.assertFalse(self.sidecar().exists())
                self.assertIsNone(cli._claude_auth_hold_refusal(self.store))
                _status, launches, _printed = self.start(
                    self.task(number + 4), _process(0, _cli(), write='src.py'))
                self.assertEqual(len(launches), 1)

    def test_a_quota_stop_is_recorded_and_gated_as_before(self):
        task_id = self.task(1)
        result, _launches, _printed = self.start(
            task_id, _process(1, _error_cli(429, result='Usage limit reached.')))
        self.assertEqual(result, 1)
        self.assertEqual(self.store.get(task_id)['developer']['error_code'],
                         'CLAUDE_QUOTA_EXHAUSTED')
        entry = self.quota()
        self.assertEqual(entry['status'], 'FAIL')
        self.assertFalse(start_failure.is_auth_hold(entry))
        self.assertEqual(_parse(entry['fresh_until']) - _parse(entry['observed_at']),
                         wa.FRESH_FOR)
        with patch.object(worker_dispatch, 'evaluate', return_value=_ALLOWED):
            self.assertEqual(wa.quota_refusal(self.store, _WORKER), wa.REFUSAL_CODE)
        self.assertTrue(cli._quota_gate_message(self.store, _WORKER, wa.REFUSAL_CODE)
                        .startswith(wa.REFUSAL_CODE + ': a fresh quota observation'))
        # A quota stop is no auth refusal: the delegate's hold check lets it pass.
        self.assertIsNone(cli._claude_auth_hold_refusal(self.store))


class AuthHoldGateTests(_Harness):
    """Acceptance 2, 8, 9, 11 and 12."""

    def refuse_first(self, *, started_at=None, extra=()):
        first = self.task(1)
        result, _launches, _printed = self.start(first, _auth_process(),
                                               started_at=started_at, extra=extra)
        self.assertEqual(result, 1)
        self.assertEqual(self.store.get(first)['developer']['error_code'], _AUTH)
        return first

    def test_hold_refuses_new_dispatch_until_a_recovery_is_recorded(self):
        first = self.refuse_first(started_at=_now() - timedelta(minutes=10))
        hold = self.quota()
        self.assertTrue(start_failure.is_auth_hold(hold))
        self.assertEqual((hold['status'], hold['source']), ('FAIL', 'LOCAL_OBSERVATION'))
        second = self.task(2)
        self.assert_refused_before_launch(second, self.start(second, _process(0, _cli(),
                                                                           write='src.py')))
        with patch.object(worker_dispatch, 'evaluate', return_value=_ALLOWED):
            self.assertEqual(wa.quota_refusal(self.store, _WORKER), wa.REFUSAL_CODE)
        self.assertTrue(cli._quota_gate_message(self.store, _WORKER, wa.REFUSAL_CODE)
                        .startswith(_HOLD))
        # The recovery command releases it.
        self.wait_after_record(first)
        self.recover(created_at=_stamp(_parse(hold['observed_at']) + timedelta(seconds=1)))
        self.assertEqual(self.quota()['source'], 'AUTHORIZED_OPERATION')
        self.assertIsNone(cli._claude_auth_hold_refusal(self.store))
        with patch.object(worker_dispatch, 'evaluate', return_value=_ALLOWED):
            self.assertIsNone(wa.quota_refusal(self.store, _WORKER))
        status, launches, _printed = self.start(second, _process(0, _cli(), write='src.py'))
        self.assertEqual(status, 0)
        self.assertEqual(len(launches), 1)

    def test_checked_dispatch_gate_refuses_with_the_auth_code(self):
        self.refuse_first()
        args = SimpleNamespace(task_id=self.task(2), provider='claude', pm_session=None,
                               owner_ref=None, executor_task='d6-task')
        with patch('llmtool.pm_caller.check_caller'), \
                patch('llmtool.load_hold.refusal', return_value=None), \
                patch.object(cli, '_auto_direct_replacement', side_effect=lambda a, s: a), \
                patch.object(worker_dispatch, 'evaluate', return_value=_ALLOWED), \
                patch.object(cli, 'run_task_delegate', return_value=0) as delegate:
            with self.assertRaises(LLMToolError) as caught:
                cli.run_task_delegate_checked(args, store=self.store)
        self.assertTrue(str(caught.exception).startswith(_HOLD))
        delegate.assert_not_called()

    def test_an_ordinary_observation_never_replaces_the_hold(self):
        self.refuse_first()
        before = self.quota()
        for code, evidence, usage in ((None, {'basis': 'CLI_USAGE', 'accepted': True},
                                       {'total_tokens': 5}),
                                      ('CLAUDE_QUOTA_EXHAUSTED', None, None)):
            record = {'task_id': '7' * 32, 'developer': {
                'assignment_id': '6' * 32, 'provider_profile': 'claude', 'state': 'BLOCKED',
                'error_code': code, 'usage': usage, 'artifact': None,
                'execution': {'status': 'DONE', 'usage_source': 'CLI_REPORTED',
                              **({'provider_evidence': evidence} if evidence else {})}}}
            with self.subTest(code=code):
                self.assertIsNotNone(wa.observe(self.store, record))
                self.assertEqual(self.quota(), before)

    def test_a_hold_recorded_between_the_check_and_the_write_is_kept(self):
        # F1: the hold check and the ordinary write are one guarded write.
        success = {'task_id': '7' * 32, 'developer': {
            'assignment_id': '6' * 32, 'provider_profile': 'claude', 'state': 'BLOCKED',
            'error_code': None, 'usage': {'total_tokens': 5}, 'artifact': None,
            'execution': {'status': 'DONE', 'usage_source': 'CLI_REPORTED',
                          'provider_evidence': {'basis': 'CLI_USAGE', 'accepted': True}}}}
        now = _now()
        prior = {'absent': None, 'fresh PASS': (now - timedelta(minutes=5), 30),
                 'expired PASS': (now - timedelta(hours=2), 30)}
        for name, state in prior.items():
            with self.subTest(prior=name):
                self.use_store(f'tasks-{name.replace(" ", "-")}')
                if state is not None:
                    observed, minutes = state
                    self.store.record_worker_observation(
                        worker_key=_WORKER, layer=wa.QUOTA_LAYER, status='PASS',
                        observed_at=_stamp(observed),
                        fresh_until=_stamp(observed + timedelta(minutes=minutes)),
                        source='LOCAL_OBSERVATION',
                        evidence_sha256=hashlib.sha256(b'earlier run').hexdigest())
                real_read = self.store.get_worker_observations
                real_write = self.store.record_worker_observation
                reads, writes = [], []

                def racing_read():
                    view = real_read()
                    if not reads:
                        # The auth refusal is recorded after the check read the entry.
                        start_failure.record_auth_hold(self.store, now - timedelta(minutes=1))
                    reads.append(1)
                    return view

                def spying_write(**observation):
                    writes.append(observation)
                    return real_write(**observation)
                with patch.object(self.store, 'get_worker_observations',
                                  side_effect=racing_read), \
                        patch.object(self.store, 'record_worker_observation',
                                     side_effect=spying_write):
                    self.assertEqual(wa.observe(self.store, success, now=now), wa.AVAILABLE)
                self.assertTrue(start_failure.is_auth_hold(self.quota()))
                ordinary = [item for item in writes if item['status'] == 'PASS']
                self.assertTrue(ordinary)
                self.assertTrue(all('expected' in item or item.get('create_only') is True
                                    for item in ordinary))

    def test_the_hold_never_lapses_when_the_observation_ages_out(self):
        # F2: the caller computes freshness inside the store's maximum age; the
        # store reads the hold as UNKNOWN afterwards, and it still refuses.
        observed = _now() - timedelta(days=WORKER_AVAILABILITY_MAX_AGE_DAYS + 1)
        fields = start_failure.auth_hold_fields(observed)
        self.assertEqual(_parse(fields['fresh_until']) - _parse(fields['observed_at']),
                         timedelta(days=WORKER_AVAILABILITY_MAX_AGE_DAYS))
        start_failure.record_auth_hold(self.store, observed)
        entry = self.quota()
        self.assertEqual(entry['status'], 'UNKNOWN')
        self.assertTrue(start_failure.is_auth_hold(entry))
        self.assertTrue(wa.fresh_quota_fail(self.store, _WORKER))
        with patch.object(worker_dispatch, 'evaluate', return_value=_ALLOWED):
            self.assertEqual(wa.quota_refusal(self.store, _WORKER), wa.REFUSAL_CODE)
        self.assertEqual(cli._claude_auth_hold_refusal(self.store), _HOLD)
        second = self.task(2)
        self.assert_refused_before_launch(second, self.start(second, _process(0, _cli(),
                                                                           write='src.py')))
        # Other workers keep the old reading of an expired FAIL.
        self.assertFalse(start_failure.is_auth_hold(entry, 'opencode-developer'))
        # The recovery command still clears it.
        self.recover(created_at=_stamp(observed + timedelta(seconds=1)))
        self.assertIsNone(cli._claude_auth_hold_refusal(self.store))
        self.assertFalse(wa.fresh_quota_fail(self.store, _WORKER))

    def test_a_failed_hold_write_still_refuses_until_recovery(self):
        # #3911 F1: the Task is marked refused, then recording the hold fails.
        failing = patch.object(self.store, 'record_worker_observation',
                               side_effect=LLMToolError('WORKER_AVAILABILITY_UNAVAILABLE'))
        first = self.refuse_first(started_at=_now() - timedelta(minutes=10),
                                  extra=(failing,))
        self.assertFalse(self.sidecar().exists())
        second = self.task(2)
        with patch.object(self.store, 'record_worker_observation',
                          side_effect=LLMToolError('WORKER_AVAILABILITY_UNAVAILABLE')):
            # The hold write fails again: still refused.
            self.assert_refused_before_launch(second, self.start(second, _process(0, _cli())))
        self.assertFalse(self.sidecar().exists())
        # With a working store the gate records the hold it found missing.
        self.assert_refused_before_launch(second, self.start(second, _process(0, _cli())))
        hold = self.quota()
        self.assertTrue(start_failure.is_auth_hold(hold))
        self.wait_after_record(first)
        self.recover(created_at=_stamp(_parse(hold['observed_at']) + timedelta(seconds=1)))
        self.assertIsNone(cli._claude_auth_hold_refusal(self.store))

    def failed_hold_refusal(self):
        """Task 1 refused with the auth code while the hold write fails (#3911 F1)."""
        started = _now() - timedelta(minutes=10)
        failing = patch.object(self.store, 'record_worker_observation',
                               side_effect=LLMToolError('WORKER_AVAILABILITY_UNAVAILABLE'))
        first = self.refuse_first(started_at=started, extra=(failing,))
        self.assertFalse(self.sidecar().exists())
        self.assertEqual(self.store.get(first)['developer']['created_at'], _stamp(started))
        return first, started

    def test_an_observation_from_before_or_the_same_second_never_covers(self):
        # #3918 F1 and PR 3929 F1 (v92), with the hold write failing so only
        # the Task record holds. The refusal is read as recorded five minutes
        # after its start. No observation from before the refusal's event
        # time covers it, a verified recovery taken after the start but before
        # the refusal included; only one strictly after that time does.
        first, started = self.failed_hold_refusal()
        store = _ShiftedStore(self.store, first, timedelta(minutes=-5))
        recorded = _parse(_refused_at(store.get(first)))
        self.assertGreater(recorded, started + timedelta(seconds=2))
        cases = (('LOCAL_OBSERVATION', started, -1, _HOLD),
                 ('LOCAL_OBSERVATION', started, 0, _HOLD),
                 ('LOCAL_OBSERVATION', started, 1, _HOLD),
                 ('LOCAL_OBSERVATION', recorded, 0, _HOLD),
                 ('LOCAL_OBSERVATION', recorded, 1, None),
                 ('TEST_FIXTURE', recorded, 1, _HOLD),
                 ('AUTHORIZED_OPERATION', started, -1, _HOLD),
                 ('AUTHORIZED_OPERATION', started, 0, _HOLD),
                 ('AUTHORIZED_OPERATION', started, 1, _HOLD),
                 ('AUTHORIZED_OPERATION', recorded, -1, _HOLD),
                 ('AUTHORIZED_OPERATION', recorded, 0, _HOLD),
                 ('AUTHORIZED_OPERATION', recorded, 1, None))
        for source, base, offset, expected in cases:
            observed = base + timedelta(seconds=offset)
            with self.subTest(source=source, base=_stamp(base), offset=offset):
                self.store.record_worker_observation(
                    worker_key=_WORKER, layer=wa.QUOTA_LAYER, status='PASS',
                    observed_at=_stamp(observed),
                    fresh_until=_stamp(observed + wa.FRESH_FOR),
                    source=source,
                    evidence_sha256=hashlib.sha256(b'another run').hexdigest())
                # Keep the entry under test: no hold is re-recorded here.
                with patch.object(start_failure, 'write_bound', return_value=False):
                    self.assertEqual(cli._claude_auth_hold_refusal(store), expected)

    def test_a_recovery_before_a_later_refusal_never_covers_it(self):
        # PR 3929 security v92 F1: a recovery is recorded for an earlier auth
        # refusal; another in-flight Claude start (begun before that recovery)
        # then returns 401 and recording its hold fails. The earlier recovery
        # is after that start but before its refusal record, so it never
        # covers it: new dispatch stays refused until a later recovery.
        now = _now()
        first = self.refuse_first(started_at=now - timedelta(minutes=30))
        hold = self.quota()
        self.assertTrue(start_failure.is_auth_hold(hold))
        # The first refusal is read as recorded 20 minutes ago; the recovery
        # is observed 12 minutes ago, so it covers that refusal only.
        recovered_at = now - timedelta(minutes=12)
        self.recover(created_at=_stamp(_parse(hold['observed_at']) + timedelta(seconds=1)),
                     now=recovered_at)
        recovery = self.quota()
        self.assertEqual((recovery['source'], recovery['observed_at']),
                         ('AUTHORIZED_OPERATION', _stamp(recovered_at)))
        early = _ShiftedStore(self.store, first, timedelta(minutes=-20))
        self.assertIsNone(cli._claude_auth_hold_refusal(early))
        # The second start began 15 minutes ago (before the recovery), and its
        # refusal is recorded now while the hold write fails.
        # Its dispatch check reads the first refusal as recorded 20 minutes ago.
        second = self.task(2)
        failing = patch.object(self.store, 'record_worker_observation',
                               side_effect=LLMToolError('WORKER_AVAILABILITY_UNAVAILABLE'))
        real_check = cli._claude_auth_hold_refusal
        shifted_check = patch.object(cli, '_claude_auth_hold_refusal',
                                     side_effect=lambda _store, **kw: real_check(early, **kw))
        result, launches, _printed = self.start(
            second, _auth_process(403), started_at=now - timedelta(minutes=15),
            extra=(failing, shifted_check))
        self.assertEqual(result, 1)
        self.assertEqual(len(launches), 1)
        self.assertEqual(self.store.get(second)['developer']['error_code'], _AUTH)
        self.assertEqual(self.store.get(second)['developer']['created_at'],
                         _stamp(now - timedelta(minutes=15)))
        self.assertEqual(self.quota(), recovery)
        # The second refusal is read as recorded one minute ago: after the
        # recovery, so the recovery does not cover it.
        view = _ShiftedStore(self.store, first, timedelta(minutes=-20),
                             also={second: timedelta(minutes=-1)})
        self.assertGreater(_parse(_refused_at(view.get(second))), recovered_at)
        with patch.object(start_failure, 'write_bound', return_value=False):
            self.assertEqual(cli._claude_auth_hold_refusal(view), _HOLD)
        # An ordinary PASS never replaces it: the missing hold is written instead.
        self.assertEqual(wa.observe(view, _success_record(), now=_now()), wa.AVAILABLE)
        renewed = self.quota()
        self.assertTrue(start_failure.is_auth_hold(renewed))
        self.assertEqual(cli._claude_auth_hold_refusal(view), _HOLD)
        # A recovery after the second refusal releases it.
        self.recover(created_at=_stamp(_parse(renewed['observed_at']) + timedelta(seconds=1)))
        self.assertIsNone(cli._claude_auth_hold_refusal(view))

    def test_an_ordinary_pass_after_a_failed_hold_write_is_no_recovery(self):
        # PR 3929 F1: the hold write failed and an already-running Claude Task
        # then ends with an ordinary PASS. The refused record is read as written
        # earlier (5 minutes), so the PASS is after it: it is still never taken
        # as a recovery; the missing hold is recorded instead.
        first, _started = self.failed_hold_refusal()
        store = _ShiftedStore(self.store, first, timedelta(minutes=-5))
        self.assertEqual(wa.observe(store, _success_record(), now=_now()), wa.AVAILABLE)
        hold = self.quota()
        self.assertTrue(start_failure.is_auth_hold(hold))
        self.assertEqual(cli._claude_auth_hold_refusal(store), _HOLD)
        second = self.task(2)
        self.assert_refused_before_launch(second, self.start(second, _process(0, _cli())))
        # A later ordinary PASS still never replaces the hold.
        wa.observe(store, _success_record(), now=_now())
        self.assertEqual(self.quota(), hold)
        # The recovery command releases it, and an ordinary observation after
        # the recovery carries it forward (quota_write saw it covered).
        self.recover(created_at=_stamp(_parse(hold['observed_at']) + timedelta(seconds=1)))
        self.assertIsNone(cli._claude_auth_hold_refusal(store))
        self.assertEqual(wa.observe(store, _success_record(), now=_now()), wa.AVAILABLE)
        after = self.quota()
        self.assertEqual((after['status'], after['source']), ('PASS', 'LOCAL_OBSERVATION'))
        self.assertIsNone(cli._claude_auth_hold_refusal(store))

    def test_a_refusal_recorded_between_the_scan_and_the_write_is_held(self):
        # PR 3929 F1 ordering: the refused record is not yet visible when the
        # ordinary write checks, and appears before its second scan.
        first, _started = self.failed_hold_refusal()
        store = _ShiftedStore(self.store, first, timedelta(0), hide_first_scan=True)
        observed = _now() - timedelta(minutes=1)
        self.assertEqual(wa.observe(store, _success_record(), now=observed), wa.AVAILABLE)
        self.assertTrue(start_failure.is_auth_hold(self.quota()))
        self.assertEqual(cli._claude_auth_hold_refusal(self.store), _HOLD)

    def test_a_task_read_failure_writes_no_ordinary_observation(self):
        _first, _started = self.failed_hold_refusal()
        with patch.object(self.store, 'task_ids',
                          side_effect=LLMToolError('TASK_STORE_UNAVAILABLE')):
            self.assertFalse(start_failure.quota_write(
                self.store, worker_key=_WORKER, layer=wa.QUOTA_LAYER, status='PASS',
                observed_at=_stamp(_now()), fresh_until=_stamp(_now() + wa.FRESH_FOR),
                source='LOCAL_OBSERVATION',
                evidence_sha256=hashlib.sha256(b'another run').hexdigest()))
            self.assertEqual(cli._claude_auth_hold_refusal(self.store), _HOLD)
        self.assertFalse(self.sidecar().exists())

    def test_coverage_compares_whole_seconds_strictly(self):
        developer = {'created_at': '2026-12-01T10:00:00Z', _REFUSED_AT: '2026-12-01T10:05:00Z'}
        record = {'updated_at': '2026-12-01T10:05:00Z', 'developer': developer}

        def refused_at(value):
            return dict(record, developer=dict(developer, **{_REFUSED_AT: value}))

        def entry(observed_at, **extra):
            return dict({'status': 'PASS', 'observed_at': observed_at,
                         'fresh_until': '2026-12-01T11:00:00Z',
                         'source': 'AUTHORIZED_OPERATION',
                         'evidence_sha256': 'a' * 64}, **extra)
        covered = start_failure.auth_refusal_covered
        self.assertFalse(covered(entry('2026-12-01T09:59:59Z'), record))
        self.assertFalse(covered(entry('2026-12-01T10:00:00Z'), record))
        # PR 3929 v92 F1: a recovery after the start but before (or in the
        # same second as) the refused record never covers it.
        self.assertFalse(covered(entry('2026-12-01T10:00:01Z'), record))
        self.assertFalse(covered(entry('2026-12-01T10:04:59Z'), record))
        self.assertFalse(covered(entry('2026-12-01T10:05:00Z'), record))
        self.assertTrue(covered(entry('2026-12-01T10:05:01Z'), record))
        self.assertTrue(covered(entry('2026-12-01T10:05:01Z', status='UNKNOWN'), record))
        self.assertFalse(covered(entry('2026-12-01T10:05:01Z', status='FAIL'), record))
        self.assertFalse(covered(entry(None), record))
        self.assertFalse(covered(entry('2026-12-01T10:05:01Z'),
                                 dict(record, developer=dict(developer, created_at=None))))
        self.assertFalse(covered(entry('2026-12-01T10:05:01Z'), refused_at(None)))
        self.assertFalse(covered(entry('2026-12-01T10:05:01Z'), refused_at('not a time')))
        # A record without the refusal's own event time (a legacy record) never covers.
        self.assertFalse(covered(entry('2026-12-01T10:05:01Z'),
                                 dict(record, developer={'created_at': developer['created_at']})))
        # PM_SPEC_CORRECTION 1: the Task's updated_at never decides; only the
        # refusal's own event time does.
        for updated_at in ('2026-12-01T11:00:00Z', '2026-12-01T09:00:00Z', None):
            moved = dict(record, updated_at=updated_at)
            self.assertTrue(covered(entry('2026-12-01T10:05:01Z'), moved))
            self.assertFalse(covered(entry('2026-12-01T10:05:00Z'), moved))
        self.assertFalse(covered(None, record))
        self.assertFalse(covered(entry('2026-12-01T10:05:01Z'), None))
        # Any other source never covers.
        for source in ('TEST_FIXTURE', None, 'OTHER'):
            self.assertFalse(covered(entry('2026-12-01T10:10:00Z', source=source), record))
        # An ordinary observation covers only strictly after the refused record.
        local = lambda observed_at: entry(observed_at, source='LOCAL_OBSERVATION')
        self.assertFalse(covered(local('2026-12-01T10:00:01Z'), record))
        self.assertFalse(covered(local('2026-12-01T10:05:00Z'), record))
        self.assertTrue(covered(local('2026-12-01T10:05:01Z'), record))
        self.assertFalse(covered(local('2026-12-01T10:05:01Z'), refused_at(None)))
        hold = start_failure.auth_hold_fields(datetime(2026, 12, 1, 10, 6, 0,
                                                       tzinfo=timezone.utc))
        self.assertFalse(covered(hold, record))


class AuthRefusalEventTimeTests(_Harness):
    """Acceptance 13: the refusal's own event time is stored once and never changes."""

    def refused(self):
        task_id = self.task(1)
        result, _launches, _printed = self.start(task_id, _auth_process(), observe=False)
        self.assertEqual(result, 1)
        return task_id, self.store.get(task_id)

    def unrelated_updates(self, task_id):
        """Later writes of the Task that are not the refusal (WAITING, a developer rewrite)."""
        task_store.enter_waiting(self.store, task_id, reason='CHECKS_PENDING',
                                 resume_condition='The checks finish.')
        developer = self.store.get(task_id)['developer']
        # A rewrite that leaves the time out keeps the stored one.
        self.store.update(task_id, developer={key: value for key, value in developer.items()
                                              if key != _REFUSED_AT})
        self.store.update(task_id, developer=dict(developer))
        return self.store.get(task_id)

    def test_the_store_records_the_time_once_with_the_refusal(self):
        self.assertEqual(task_store.AUTH_REFUSED_AT, start_failure.AUTH_REFUSED_AT)
        task_id, record = self.refused()
        stamp = _refused_at(record)
        developer = record['developer']
        self.assertEqual(developer['error_code'], _AUTH)
        self.assertLessEqual(_parse(developer['created_at']), _parse(stamp))
        self.assertLessEqual(_parse(stamp), _parse(record['updated_at']))
        self.wait_past(record['updated_at'])
        after = self.unrelated_updates(task_id)
        self.assertEqual(_refused_at(after), stamp)
        self.assertGreater(_parse(after['updated_at']), _parse(stamp))
        # Whether a recovery covers it is the same before and after those writes.
        recovery = {'status': 'PASS', 'source': 'AUTHORIZED_OPERATION',
                    'evidence_sha256': hashlib.sha256(b'relay').hexdigest()}
        for offset, expected in ((-1, False), (0, False), (1, True)):
            observed = _stamp(_parse(stamp) + timedelta(seconds=offset))
            entry = dict(recovery, observed_at=observed,
                         fresh_until=_stamp(_parse(observed) + wa.FRESH_FOR))
            with self.subTest(offset=offset):
                self.assertIs(start_failure.auth_refusal_covered(entry, record), expected)
                self.assertIs(start_failure.auth_refusal_covered(entry, after), expected)

    def test_the_store_refuses_a_changed_or_dropped_time(self):
        task_id, record = self.refused()
        developer = record['developer']
        other = _stamp(_parse(_refused_at(record)) - timedelta(minutes=5))
        dropped = {key: value for key, value in developer.items() if key != _REFUSED_AT}
        cases = {'a changed time': dict(developer, **{_REFUSED_AT: other}),
                 'another outcome': dict(developer, error_code='CLAUDE_STATUS_FAILED'),
                 'another outcome without the time':
                     dict(dropped, error_code='CLAUDE_STATUS_FAILED')}
        for name, changed in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(LLMToolError) as caught:
                    self.store.update(task_id, developer=changed)
                self.assertEqual(caught.exception.task_store_error_code,
                                 task_store.AUTH_REFUSAL_TIME_IMMUTABLE)
                self.assertEqual(self.store.get(task_id), record)

    def test_only_the_store_sets_the_time(self):
        stamp = '2026-12-01T10:05:00Z'
        refusal = {'assignment_id': '1' * 32, 'provider_profile': 'claude',
                   'error_code': _AUTH, 'state': 'BLOCKED'}
        helper = task_store._with_auth_refusal_time
        # A caller never supplies a time, also not for a new refusal.
        with self.assertRaises(LLMToolError) as caught:
            helper(None, dict(refusal, **{_REFUSED_AT: stamp}), stamp)
        self.assertEqual(caught.exception.task_store_error_code,
                         task_store.AUTH_REFUSAL_TIME_IMMUTABLE)
        # The first write of a refusal gets this write's own time.
        self.assertEqual(helper(None, refusal, stamp), dict(refusal, **{_REFUSED_AT: stamp}))
        stored = dict(refusal, **{_REFUSED_AT: stamp})
        later = '2026-12-01T11:00:00Z'
        self.assertEqual(helper(stored, refusal, later), stored)
        self.assertEqual(helper(stored, stored, later), stored)
        # A new assignment starts without one; a later refusal of it gets its own.
        retry = dict(refusal, assignment_id='2' * 32, error_code=None, state='DEVELOPER_PENDING')
        self.assertEqual(helper(stored, retry, later), retry)
        self.assertEqual(helper(stored, dict(refusal, assignment_id='2' * 32), later),
                         dict(refusal, assignment_id='2' * 32, **{_REFUSED_AT: later}))
        # Any other outcome never carries the time.
        self.assertFalse(task_store._valid_auth_refusal_time(
            dict(refusal, error_code='CLAUDE_STATUS_FAILED', **{_REFUSED_AT: stamp})))
        self.assertFalse(task_store._valid_auth_refusal_time(
            dict(refusal, **{_REFUSED_AT: 'not a time'})))
        self.assertTrue(task_store._valid_auth_refusal_time(stored))

    def test_a_later_unrelated_update_never_undoes_a_recovery(self):
        # The hold write failed, so only the Task record holds. A verified
        # recovery observed after the refusal covers it; a later unrelated
        # write of the Task (which moves its updated_at past the recovery)
        # never makes it uncovered again, and nothing re-records the hold.
        first, _started = self.failed_hold_refusal_record()
        stamp = _refused_at(self.store.get(first))
        self.wait_past(stamp)
        observed = _parse(stamp) + timedelta(seconds=1)
        self.store.record_worker_observation(
            worker_key=_WORKER, layer=wa.QUOTA_LAYER, status='PASS',
            observed_at=_stamp(observed), fresh_until=_stamp(observed + wa.FRESH_FOR),
            source='AUTHORIZED_OPERATION', evidence_sha256=hashlib.sha256(b'relay').hexdigest())
        recovery = self.quota()
        self.assertIsNone(cli._claude_auth_hold_refusal(self.store))
        self.wait_past(_stamp(observed))
        after = self.unrelated_updates(first)
        self.assertGreater(_parse(after['updated_at']), observed)
        self.assertEqual(_refused_at(after), stamp)
        self.assertIsNone(cli._claude_auth_hold_refusal(self.store))
        self.assertEqual(self.quota(), recovery)

    def failed_hold_refusal_record(self):
        """Task 1 refused with the auth code while the hold write fails (#3911 F1)."""
        started = _now() - timedelta(minutes=10)
        failing = patch.object(self.store, 'record_worker_observation',
                               side_effect=LLMToolError('WORKER_AVAILABILITY_UNAVAILABLE'))
        first = self.task(1)
        result, _launches, _printed = self.start(first, _auth_process(), started_at=started,
                                               extra=(failing,))
        self.assertEqual(result, 1)
        self.assertFalse(self.sidecar().exists())
        self.assertEqual(self.store.get(first)['developer']['error_code'], _AUTH)
        return first, started


class AuthRefusalRetryAllowanceTests(unittest.TestCase):
    """Acceptance 3: an auth refusal is account-side and never uses up a retry."""

    def test_an_empty_auth_refusal_is_account_side(self):
        record = status_pure.status_failed_record(error_code=_AUTH)
        self.assertTrue(start_failure.is_account_side_failure(record['developer']))
        self.assertEqual(start_failure.record_checks(record), start_failure.Verdict(False, 2))
        self.assertEqual(start_failure.retry_checks(record), start_failure.Verdict(True, None))
        busy = status_pure.status_failed_record(
            error_code=_AUTH, claude_failure_evidence=dict(status_pure.EVIDENCE, num_turns=2))
        self.assertFalse(start_failure.is_account_side_failure(busy['developer']))

    def test_an_archived_auth_refusal_is_not_counted(self):
        failed = dict(status_pure.status_failed_record(error_code=_AUTH)['developer'],
                      assignment_id='5' * 32)
        true_failure = dict(failed, error_code='CLAUDE_CONFIG_INVALID')

        def archive(developer, retry_id):
            return {'failed_developer': developer, 'record_sha256': 'd' * 64,
                    'retry_assignment_id': retry_id, 'd6_head': '8' * 40,
                    'retried_at': '2026-12-01T00:00:00Z', 'pm_session_id': 'pm-auth-retry'}
        count = start_failure.count_true_start_retries
        self.assertEqual(count({'start_failures': [archive(failed, '4' * 32)]}, limit=2), 0)
        self.assertEqual(count({'start_failures': [archive(true_failure, '4' * 32)]},
                               limit=2), 1)


class AuthRefusalRetryStartTests(wired.TaskRetryStartTests):
    """The real retry-start command on a Task whose run ended CLAUDE_AUTH_REFUSED."""

    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve() / 'home'
        environment = patch.dict(os.environ, {
            'HOME': str(home),
            'XDG_CONFIG_HOME': str(home / '.config'),
        })
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_STATE_HOME', None)

    def auth_refused(self, record):
        failed = dict(record['developer'], error_code=_AUTH,
                      claude_failure_evidence=dict(status_pure.EVIDENCE),
                      execution={
                          'status': 'BLOCKED', 'native_session_id': None,
                          'process_exit_code': 1,
                          'stdout_sha256': wired._sha256('auth refusal output'),
                          'elapsed_ms': 3700, 'cleanup_status': 'CONFIRMED',
                          'usage_source': 'UNKNOWN', 'source_bytes': None,
                          'source_file_count': None, 'source_manifest_sha256': None})
        self.store.force(record['task_id'], developer=failed)
        return self.store.get(record['task_id'])

    def test_retry_of_an_auth_refusal_does_not_use_up_an_attempt(self):
        record = self.auth_refused(self.started_task())
        status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        self.assert_retried(self.store.get(record['task_id']), record['developer'],
                            record['completion'])
        self.assertEqual(cli._start_retry_count(self.store.get(record['task_id'])), 0)

    def test_retry_of_a_true_start_failure_still_counts(self):
        record = self.started_task()
        status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        self.assertEqual(cli._start_retry_count(self.store.get(record['task_id'])), 1)


def load_tests(loader, tests, pattern):
    # Run this module's own tests, not the inherited TaskRetryStartTests ones.
    suite = unittest.TestSuite()
    for case in (ClaudeRouteAuthCodeTests, AuthRefusalRecordTests, AuthHoldGateTests,
                 AuthRefusalEventTimeTests, AuthRefusalRetryAllowanceTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    for name in loader.getTestCaseNames(AuthRefusalRetryStartTests):
        if name in AuthRefusalRetryStartTests.__dict__:
            suite.addTest(AuthRefusalRetryStartTests(name))
    return suite


if __name__ == '__main__':
    unittest.main()
