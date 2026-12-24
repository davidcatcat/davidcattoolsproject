"""#2793: the refusal of a stopped project repair names the command that starts it again.

The fixture is that of the repair module: a throwaway project with real
protected Git, and stand-ins for GitHub, the push and the Reviewer. The
Developer record of each case is written by the real delegate, whose route
runner (the start of the AI program) is the stand-in, with what this host
cannot give: the project's trust file, the role profile, the program's path, the
role cards and their ledger, the write sandbox and the Owner policy file. The
printed Task view and the result callback after a finished run are left out. No
program is started and no network is used.
"""

import contextlib
import copy
import hashlib
import io
import os
import shlex
import subprocess
from types import SimpleNamespace
from unittest import mock

from llmtool import (start_failure, task_advance, task_completion, task_submission_cli as cli,
                     trust, worker_dispatch)
from llmtool.cli import parser_for_cli
from llmtool.developer_routes import RouteError
from llmtool.errors import LLMToolError

import test_project_publish_advance_2793 as base
import test_project_repair_end_message_2793 as end
import test_project_review_repair_2793 as formal
import test_task_retry_start as retry

PM_SESSION = 'pm-' + '9' * 32
RUN = 'stopped-run-session-1'
STOPPED = (
    'The one repair of pull request #17 was stopped before it did any work. Nothing was '
    'published or merged. {first}Start the same repair again with: llmtool task retry-start '
    '{task} --executor-task ' + base.EXECUTOR + '. After that llmtool task advance goes on.')
WAIT = 'The quota of its AI program is used up, so wait for the quota first. '
SIGN_IN = 'The sign-in of its AI program was refused, so sign in there again first. '
# The fixture forbids these unprotected reads to advance; the delegate itself
# makes them after its own project worktree check.
DELEGATE_GIT = {name: getattr(task_completion, name)
                for name in ('collect_git_snapshot', '_git', '_reject_legacy_grafts')}
POPEN = subprocess.Popen


class DelegateStore(retry.GateStore):
    """The retry module's store, with the two reads the repair cap and quota gate make."""

    def completion_d6_task_ids(self, executor_task):
        return [task_id for task_id in self.task_ids() if (
            self.records[task_id].get('completion') or {}).get('executor_task_id') ==
            executor_task]

    def get_worker_observations(self):
        layer = {'status': 'UNKNOWN', 'observed_at': None}
        return {worker: {'quota': dict(layer), 'route': dict(layer)}
                for worker in worker_dispatch.WORKERS}


def stopped(code, *, turns=None, quota_head=None):
    """A route runner whose program ended with ``code``, as run_route raises it."""
    def run(route, request, *, gate, boundary, snapshot, on_launch,
            max_stdout_bytes, max_stderr_bytes, **_child):
        gate()
        on_launch()
        error = RouteError(code, progress=None if quota_head is None else {
            'state': 'QUOTA_EXHAUSTED', 'head_sha': quota_head, 'changed_files': [],
            'unfinished_checks': ['UNKNOWN'], 'session_id': RUN})
        error.execution_facts = {
            'process_exit_code': 1, 'stdout_sha256': hashlib.sha256(b'stopped').hexdigest(),
            'elapsed_ms': 1200, 'cleanup_status': 'CONFIRMED'}
        if turns is not None:
            route.cli_fields = {'is_error': True, 'num_turns': turns}
        raise error
    return run


def finished(change=None):
    """A route runner whose program ended well, after ``change`` when one is given."""
    def run(route, request, *, gate, boundary, snapshot, on_launch,
            max_stdout_bytes, max_stderr_bytes, **_child):
        gate()
        on_launch()
        if change is not None:
            change()
        return SimpleNamespace(
            model='fixture-model', session_id=RUN, exit_code=0,
            stdout_sha256=hashlib.sha256(b'finished').hexdigest(), elapsed_ms=1200,
            cleanup_status='CONFIRMED', usage=None, provider_evidence=None)
    return run


class StoppedRepairTests(end._EndMixin, formal.ProjectRepairTests):
    # The chain has its own module; only its fixture is used here.
    test_one_repair_pass_and_merge_on_same_pull = None
    test_second_fail_and_extra_members_stop = None

    def setUp(self):
        super().setUp()
        self.runner = None
        self.root['developer'].update(egress_basis='Synthetic fixture prose only.',
                                      created_at='2026-12-19T00:00:00Z')
        self.root['pm_session_id'] = PM_SESSION

    def use_route(self, profile):
        self.root['developer']['provider_profile'] = profile
        if profile == 'agy':
            # The formal Reviewer needs a known, other model family.
            self.root['developer']['model'] = 'gemini-fixture'
        self.registration = base.dataclasses.replace(
            self.registration, trusted_agent_id=profile + '-developer')

    def create(self, args, *, store, task_id, input_stream, return_record):
        member = super().create(args, store=store, task_id=task_id, input_stream=input_stream,
                                return_record=return_record)
        run_id, digest = '7' * 32, '8' * 64
        member.update(
            schema_version=2, run_id=run_id, state='PM_RESPONDED', pm_session_id=PM_SESSION,
            request='Repair the report.', response='The bounded repair is recorded.',
            task_binding=dict(task_id=task_id, run_id=run_id, contract_digest=digest),
            developer=None, completion=None)
        return member

    @contextlib.contextmanager
    def delegate_host(self):
        """What the delegate needs from a host and this one cannot give."""
        config = SimpleNamespace(
            project_id=base.KEY, data_class='INTERNAL', allowed_providers=('claude', 'agy'),
            repository={'allowed_origins': [base.ORIGIN]})
        profile = ('fixture-model', 'medium')
        home = str(self.fx.home)
        with contextlib.ExitStack() as stack:
            for patcher in (
                    mock.patch.dict(os.environ, {
                        'HOME': home, 'XDG_CONFIG_HOME': home + '/config',
                        'XDG_STATE_HOME': home + '/state', 'CODEX_THREAD_ID': '',
                        'CLAUDE_CODE_SESSION_ID': PM_SESSION}),
                    mock.patch.object(trust, 'load_trust', return_value=config),
                    mock.patch.object(worker_dispatch, 'evaluate', side_effect=(
                        lambda worker, *_args: worker_dispatch.PolicyDecision(
                            worker, True, 'OWNER_POLICY_ALLOWED', 'a' * 64))),
                    mock.patch.object(cli, '_claude_developer_profile',
                                      return_value=(*profile, '/nonexistent/config')),
                    mock.patch.object(cli, '_agy_developer_profile', return_value=profile),
                    mock.patch.object(cli.shutil, 'which', return_value='/nonexistent/program'),
                    mock.patch.object(cli, 'for_platform', return_value=retry.Boundary()),
                    mock.patch.object(cli, '_developer_card_prefix',
                                      return_value=(retry.CARD, 'b' * 64)),
                    mock.patch.object(cli, '_record_skill_delivery'),
                    mock.patch.object(cli, '_task_view', return_value={}),
                    mock.patch.object(cli, 'run_task_direct_result_event', return_value=0),
                    mock.patch.multiple(task_completion, **DELEGATE_GIT),
                    mock.patch.object(subprocess, 'Popen', POPEN),
                    contextlib.redirect_stdout(io.StringIO())):
                stack.enter_context(patcher)
            yield

    def delegate_store(self):
        store = DelegateStore()
        for record in self.records.values():
            store.add(record)
        return store

    def write(self, args, *, store):
        """The repair's first start: the real delegate with the case's route runner."""
        saved = self.delegate_store()
        start = {'claude': cli.run_task_claude_delegate, 'agy': cli.run_task_agy_delegate}
        with self.delegate_host():
            status = start[args.provider](args, store=saved, route_runner=self.runner)
        self.records[args.task_id].update(saved.get(args.task_id))
        return status

    def repair(self, runner):
        """Start the one repair, which ends as ``runner`` does; its stored Task."""
        self.runner = runner
        started = self.step()
        self.assertEqual(started['step'], 'REPAIR_REVIEW', started)
        claim, = self.root['review_repair_claims']
        return self.records[claim['repair_task_id']]

    def assert_stopped(self, member, first=''):
        self.assert_end(STOPPED.format(first=first, task=member['task_id']))

    def test_claude_without_changes(self):
        self.use_route('claude')
        member = self.repair(finished())
        self.assertEqual((member['developer']['state'], member['developer']['error_code']),
                         ('BLOCKED', 'CLAUDE_NO_CHANGES'))
        self.assert_end(end.NO_CHANGE)

    def test_agy_quota_stop_needs_the_unchanged_worktree(self):
        self.use_route('agy')
        member = self.repair(stopped('AGY_QUOTA_EXHAUSTED', quota_head=self.fx.start))
        self.assertEqual((member['developer']['state'], member['developer']['error_code']),
                         ('BLOCKED', 'AGY_QUOTA_EXHAUSTED'))
        self.assert_stopped(member, WAIT)
        (self.fx.worktree / 'README').write_text('left\n', encoding='utf-8')
        self.assert_end(None)

    def test_unknown_end_and_running_repair(self):
        self.use_route('claude')
        member = self.repair(stopped('CLAUDE_OUTPUT_INVALID'))
        self.assertEqual(member['developer']['state'], 'BLOCKED')
        self.assert_end(None)
        with mock.patch.dict(member['developer'], state='DEVELOPER_DISPATCHING',
                             error_code=None, dispatch_boundary='STARTING'):
            self.assert_end(None)

    def test_refused_sign_in(self):
        self.use_route('claude')
        member = self.repair(stopped(start_failure.AUTH_REFUSAL_CODE, turns=1))
        self.assertEqual(member['developer']['state'], 'BLOCKED')
        self.assert_stopped(member, SIGN_IN)

    def test_unavailable_end_with_and_without_a_new_start(self):
        self.use_route('claude')
        member = self.repair(stopped('CLAUDE_OUTPUT_INVALID'))
        with mock.patch.dict(member['developer'], state='DEVELOPER_UNAVAILABLE',
                             error_code=start_failure.REMOTE_HOST_BUSY, execution=None):
            member['developer'].pop('claude_failure_evidence', None)
            self.assert_stopped(member)
            member['developer']['error_code'] = 'CLAUDE_RESULT_UNKNOWN'
            self.assert_end(end.NO_CHANGE)

    def test_the_command_of_a_quota_stop_starts_the_repair_again(self):
        self.use_route('claude')
        member = self.repair(stopped('CLAUDE_QUOTA_EXHAUSTED', quota_head=self.fx.start))
        failed = copy.deepcopy(member['developer'])
        self.assertEqual((failed['state'], failed['error_code']),
                         ('BLOCKED', 'CLAUDE_QUOTA_EXHAUSTED'))
        self.assert_stopped(member, WAIT)
        command = self.step()['message'].split('again with: ')[1].split('. After')[0]
        args = parser_for_cli().parse_args(shlex.split(command)[1:])
        store = self.delegate_store()
        fix = finished(lambda: (self.fx.worktree / 'README').write_text(
            'fixed\n', encoding='utf-8'))
        with self.delegate_host():
            # The checks are the real ones: another worktree name is refused.
            with self.assertRaisesRegex(LLMToolError, 'START_RETRY_D6_CHANGED'):
                cli.run_task_retry_start(
                    SimpleNamespace(**dict(vars(args), executor_task='other')),
                    store=store, route_runner=fix)
            self.assertEqual(cli.run_task_retry_start(args, store=store, route_runner=fix), 0)
        member.update(store.get(member['task_id']))
        self.assertEqual(member['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(member['start_failures'][0]['failed_developer'], failed)
        planned = task_advance.plan_advance(task_id=base.TASK_ID, store=self.db)
        self.assertEqual((planned['step'], planned['codes']), ('PUBLISH', []))
