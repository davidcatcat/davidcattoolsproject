"""Drive one project repair through advance with the protected worktree fixture."""

import dataclasses
import hashlib
import json
from functools import partial
from types import SimpleNamespace
from unittest import mock

from llmtool import formal_review_setting, lineage_counts, project_publish
from llmtool import project_check_store as checks
from llmtool import review_dispatch, review_repair, task_advance, task_completion
from llmtool import task_submission_cli

import test_project_publish_advance_2793 as base
from test_project_merge_decision_2793 import CI


class ProjectRepairTests(base._Base):
    def setUp(self):
        super().setUp()
        self.project.permissions.update(merge=True, branch_push=True, pull_request_write=True)
        self.project.ci_trust = CI
        self.remote['task'] = self.fx.start
        self.root = self.task(['README'])
        self.root.update(record_sha256='b' * 64, task_binding=dict(contract_digest='d' * 64),
                         published_pr=dict(pr=17, head_sha=self.fx.start),
                         pm_provenance=dict(pm_native_session_id='session', pm_cwd=self.fx.root),
                         pm_assignment=dict(goal='Update the report'), review_dispatch_claim=[])
        self.root['developer'].update(provider_profile='claude', read_paths=['README'],
                                      backend_session_semantics='CLI_REPORTED_SESSION_ID',
                                      acceptance=['Correct the report'])
        self.records = {base.TASK_ID: self.root}
        self.db = self.store(self.root)
        self.db.task_ids = lambda: list(self.records)
        self.db.get = self.records.__getitem__
        self.db.compare_and_update = self.update
        self.db.record_completion_event = self.event
        self.db.record_published_pr = self.publish
        self.calls, self.comments = [], []
        self.enterContext(self.stand_ins())

        def patch(obj, name, **kwargs):
            return self.enterContext(mock.patch.object(obj, name, **kwargs))

        patch(formal_review_setting, 'required', return_value=True)
        patch(project_publish, 'project_publish_gh', side_effect=self.github)
        patch(task_completion, '_github_get', side_effect=self.fail_if_called('own GitHub'))
        # Formal verdict parsing looks up repair handoffs without forwarding
        # advance's store. Resolve them against the same in-memory project.
        patch(task_completion, '_head_writer_families',
              side_effect=partial(task_completion._head_writer_families, store=self.db))
        patch(review_dispatch, '_resolve_github_login', return_value='reviewer')
        patch(review_repair.shutil, 'which', return_value='/fixture')
        patch(review_repair.worker_dispatch, 'evaluate', return_value=SimpleNamespace(allowed=True))
        patch(review_repair.worker_availability, 'route_pause_code', return_value=None)
        patch(review_repair, '_repair_quota_gate', return_value=(False, None))
        patch(task_submission_cli, 'run_task_record_pm', side_effect=self.create)
        self.delegate = patch(task_submission_cli, 'run_task_delegate', side_effect=self.write)
        self.push = patch(base.network, 'push_commit', side_effect=self.pushed)
        self.dispatch = patch(review_dispatch, 'dispatch_review', return_value={'state': 'COMPLETED'})
        keys = base.KEY, base.TASK_ID, self.fx.start, self.project.trust_digest
        checks.claim_project_check_record(*keys, ['unit'])
        checks.save_project_check_outcome(*keys, 'unit', checks.OUTCOME_PASS)
        checks.save_project_check_decision(*keys, checks.DECISION_PASSED)
        self.verdict('FAIL')

    def verdict(self, word):
        head = self.remote['task']
        version = len(self.comments) + 1
        status = 'FIX' if word == 'FAIL' else 'PASS'
        finding = ('Finding: F1 [High] README correct the result' if word == 'FAIL'
                   else 'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT')
        text = (f'<!-- activity: type=review_verdict actor=Codex target=PM status={status} -->\n'
                f'Verdict: {word} | Version: v{version} | HEAD: {head}\n{finding}\n'
                f'LLMTOOL-REVIEW-BINDING v1 task={base.TASK_ID} run={base.RUN_ID} '
                f'contract={"d" * 64} head={head}')
        stamp = '2026-12-19T00:00:00Z'
        self.comments.append(dict(id=version, body=text, user=dict(login='reviewer'),
                                  created_at=stamp))
        self.root['review_dispatch_claim'].append(dict(
            executor_task=base.EXECUTOR, pr=17, head_sha=head, state='COMPLETED',
            version=version, review_kind='formal', updated_at=stamp,
            review_result=dict(task_id=base.TASK_ID, run_id=base.RUN_ID, contract_digest='d' * 64,
                               head=head, verdict=word, review_text=text)))

    def github(self, root, args):
        self.calls.append(args)
        path = args[1]
        if '/comments?' in path:
            answer = self.comments
        elif path.endswith('/merge'):
            answer = dict(merged=True, sha=self.fx.main_head)
        else:
            repo = dict(full_name=base.SLUG)
            answer = dict(number=17, state='open', merged=False,
                          base=dict(repo=repo, ref='main'),
                          head=dict(repo=repo, ref='task', sha=self.remote['task']))
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode())

    def event(self, task_id, **event):
        self.records[task_id].setdefault('completion_events', []).append(dict(event, state='PENDING'))
        return dict(created=True)

    def update(self, task_id, *, expected, **changes):
        for key, value in expected.items():
            self.assertEqual(self.records[task_id].get(key), value)
        self.records[task_id].update(changes)

    def create(self, args, *, store, task_id, input_stream, return_record):
        response = json.loads(json.load(input_stream)['response'])
        member = dict(task_id=task_id, project_id=base.KEY,
                      pm_assignment=response['developer_assignment'])
        self.records[task_id] = member
        return member

    def write(self, args, *, store):
        self.assertEqual((args.cwd, args.executor_task), (self.fx.root, base.EXECUTOR))
        self.assertEqual(args.repair_packet['failed_head'], self.fx.start)
        (self.fx.worktree / 'README').write_text('fixed\n', encoding='utf-8')
        artifact = base.runner.run_project_git(
            self.fx.root, self.fx.common,
            ['diff', '--binary', '--no-ext-diff', '--no-textconv', '--no-renames', self.fx.start],
            allowed_origins=[base.ORIGIN]).stdout
        store.get(args.task_id).update(
            completion=self.root['completion'],
            developer=dict(self.root['developer'], artifact=artifact.decode(),
                           artifact_sha256=hashlib.sha256(artifact).hexdigest()))
        return 0

    def pushed(self, root, common, slug, origins, head, branch):
        self.assertEqual((slug, branch), (base.SLUG, 'task'))
        self.assertNotEqual(head, self.fx.start)
        self.assertEqual(self.fx.registered_head(), head)
        for commit in (self.fx.start, head):
            record = checks.load_project_check_record(
                base.KEY, base.TASK_ID, commit, self.project.trust_digest)
            self.assertEqual(record.decision, checks.DECISION_PASSED)
        self.remote[branch] = head

    def publish(self, task_id, number, head):
        self.assertEqual((task_id, number, head), (base.TASK_ID, 17, self.remote['task']))
        self.registration = dataclasses.replace(self.registration, result_sha=head)
        self.root['published_pr'] = dict(pr=number, head_sha=head)

    def step(self):
        result = task_advance.advance(task_id=base.TASK_ID, store=self.db,
                                      record_result_call=self.record_result)
        self.assert_nothing_unprotected()
        self.assertTrue(all(call[1].startswith(f'repos/{base.SLUG}/') for call in self.calls))
        return result

    def republish(self):
        first = self.step()
        self.assertEqual(first.get('step'), 'REPAIR_REVIEW', first)
        self.delegate.assert_called_once()
        self.assertEqual(lineage_counts.chain_review_repairs(self.db, self.root), 1)
        published = self.step()
        self.assertEqual(published.get('step'), 'PUBLISH', published)
        self.push.assert_called_once()
        self.assertEqual(self.step()['step'], 'DISPATCH_REVIEW')
        self.assertEqual(self.dispatch.call_args.kwargs['version'], 2)
        self.assertEqual(self.dispatch.call_args.kwargs['pr_number'], 17)

    def test_one_repair_pass_and_merge_on_same_pull(self):
        self.republish()
        self.verdict('PASS')
        merged = self.step()
        self.assertEqual(merged['step'], 'PROJECT_MERGED', merged)
        self.assertEqual(self.calls[-1][1], f'repos/{base.SLUG}/pulls/17/merge')
        self.assertEqual(self.calls[-1][-1], 'sha=' + self.remote['task'])
        self.assertTrue(all(call[3] == 'GET' for call in self.calls[:-1]))

    def test_second_fail_and_extra_members_stop(self):
        self.republish()
        self.verdict('FAIL')
        self.assertEqual(self.step()['codes'], [task_advance.PROJECT_REPAIR_CHAIN_UNSUPPORTED])
        self.delegate.assert_called_once()
        self.root['review_dispatch_claim'].pop()
        self.verdict('PASS')
        claims = self.root['review_repair_claims']
        claims.append(dict(claims[0], attempt=2))
        self.assertEqual(self.step()['codes'], [task_advance.PROJECT_REPAIR_CHAIN_UNSUPPORTED])
        claims.pop()
        self.root['continues'] = 'a' * 32
        self.assertEqual(self.step()['codes'], [task_advance.PROJECT_REPAIR_CHAIN_UNSUPPORTED])
        self.assertTrue(all(call[3] == 'GET' for call in self.calls))
        self.assertNotIn('merge_attempt', self.root)
