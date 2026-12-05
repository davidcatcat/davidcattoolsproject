"""Issue #3589: consecutive supersede-closure runs share the GitHub read cap.

The command trusts at most MAX_GITHUB_READS GitHub reads per run. Before this
change every run visited the same Tasks in the same order, so a candidate behind
the cap was a read doubt in every run and could never be reached. These tests
drive the command with a counting fake GitHub reader and a real TaskStore: a
bounded series of execute runs must reach every candidate, no single run may
exceed the read cap, and every replaced Task is ended by the end of the series.

The fixtures carry no secret-shaped text: only Task IDs, PR and Issue numbers,
SHAs and a placeholder repository name.
"""

import unittest
from pathlib import Path

import test_supersede_closure_3364 as closure
from llmtool import supersede_closure


class SupersedeProgressBase(closure.SupersedeBase):
    session = 'pm-supersede-progress-3589'

    def progress_path(self):
        root = Path(self.store.root)
        # The TaskStore validates its root as an owner-only 0700 directory, so
        # the fixture creates it with that mode before writing the sidecar.
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        root.chmod(0o700)
        return Path(supersede_closure._progress_path(self.store, self.session))

    def open_candidate(self, pr, issue):
        self.gh.pr(pr, state='OPEN')
        return self.target(pr=pr, issue=issue)

    def replaced_candidate(self, pr, issue):
        self.gh.pr(pr)
        self.gh.issue(issue)
        return self.target(pr=pr, issue=issue)

    def pr_reads(self, calls):
        return {int(call[2]) for call in calls if call[0] == 'pr'}


class ReadingCapRotationTests(SupersedeProgressBase):
    def test_consecutive_runs_reach_every_candidate_within_the_cap(self):
        open_prs = list(range(10000, 10205))
        replaced_prs = list(range(20000, 20010))
        replaced = {}
        for index, pr in enumerate(open_prs):
            self.open_candidate(pr, 40000 + index)
        for index, pr in enumerate(replaced_prs):
            replaced[pr] = self.replaced_candidate(pr, 30000 + index)
        candidates = set(open_prs) | set(replaced_prs)

        seen, runs = set(), 0
        while runs < 6:
            before = len(self.gh.calls)
            code, _out = self.run_cli(execute=True)
            used = len(self.gh.calls) - before
            self.assertIn(code, (0, 1))
            self.assertLessEqual(used, supersede_closure.MAX_GITHUB_READS)
            seen.update(self.pr_reads(self.gh.calls[before:]))
            runs += 1
            if candidates <= seen and all(
                    self.state(task_id) == 'ABANDONED'
                    for task_id in replaced.values()):
                break

        self.assertLessEqual(runs, 6)
        self.assertLessEqual(candidates, seen)
        for pr, task_id in replaced.items():
            with self.subTest(pr=pr):
                self.assertEqual(self.state(task_id), 'ABANDONED')

    def test_a_short_run_visits_every_candidate_and_leaves_other_sessions_alone(self):
        own_prs = list(range(50000, 50005))
        replaced = {
            50000: self.replaced_candidate(50000, 60000),
            50001: self.replaced_candidate(50001, 60001),
        }
        for pr in own_prs[2:]:
            self.open_candidate(pr, 60000 + (pr - 50000))
        foreign = self.target(pm_session_id='pm-other-progress-3589',
                              pr=59999, issue=69999)
        self.gh.pr(59999)
        self.gh.issue(69999)

        before = len(self.gh.calls)
        code, out = self.run_cli(execute=True)
        used = len(self.gh.calls) - before
        self.assertEqual(code, 0)
        self.assertLessEqual(used, supersede_closure.MAX_GITHUB_READS)
        self.assertEqual(self.pr_reads(self.gh.calls[before:]), set(own_prs))
        self.assertEqual(out['ended'], 2)
        self.assertEqual(self.ended_ids(out), sorted(replaced.values()))
        self.assertIn(foreign, out['foreign_tasks'])
        self.assertNotEqual(self.state(foreign), 'ABANDONED')


class ReadCapBoundaryTests(SupersedeProgressBase):
    def test_one_candidate_over_the_cap_is_reached_on_the_next_run(self):
        # Exactly one Task more than the cap: the last Task in visiting order is
        # the one the first run cannot read. It must be read first next time.
        cap = supersede_closure.MAX_GITHUB_READS
        created = []
        for offset in range(cap + 1):
            pr, issue = 80000 + offset, 90000 + offset
            created.append((self.open_candidate(pr, issue), pr, issue))
        last_id, last_pr, last_issue = max(created)
        # Make the Task behind the cap a replaced one so it must also be ended.
        self.gh.pr(last_pr)
        self.gh.issue(last_issue)
        candidates = {pr for _, pr, _ in created}

        seen, runs = set(), 0
        while runs < 4:
            before = len(self.gh.calls)
            code, _out = self.run_cli(execute=True)
            used = len(self.gh.calls) - before
            self.assertIn(code, (0, 1))
            self.assertLessEqual(used, cap)
            seen.update(self.pr_reads(self.gh.calls[before:]))
            runs += 1
            if candidates <= seen and self.state(last_id) == 'ABANDONED':
                break

        self.assertLessEqual(runs, 3)
        self.assertLessEqual(candidates, seen)
        self.assertEqual(self.state(last_id), 'ABANDONED')


class SessionIsolationTests(SupersedeProgressBase):
    def test_another_sessions_run_does_not_clear_this_sessions_cursor(self):
        cap = supersede_closure.MAX_GITHUB_READS
        candidates = set()
        for offset in range(cap + 1):
            pr, issue = 85000 + offset, 95000 + offset
            self.open_candidate(pr, issue)
            candidates.add(pr)

        before = len(self.gh.calls)
        code, _out = self.run_cli(execute=True)
        self.assertIn(code, (0, 1))
        self.assertLessEqual(len(self.gh.calls) - before, cap)
        first_seen = self.pr_reads(self.gh.calls[before:])
        own_path = self.progress_path()
        self.assertTrue(own_path.exists())

        # A run for a session with no candidate Tasks finishes a cycle and
        # clears only its own cursor, never this session's pending one.
        code, out = self.run_cli(execute=True, pm_session='pm-other-progress-3589')
        self.assertEqual((code, out['visited'], out['ended']), (0, 0, 0))
        self.assertTrue(own_path.exists())

        before = len(self.gh.calls)
        code, _out = self.run_cli(execute=True)
        self.assertIn(code, (0, 1))
        self.assertLessEqual(len(self.gh.calls) - before, cap)
        second_seen = self.pr_reads(self.gh.calls[before:])

        self.assertLessEqual(candidates, first_seen | second_seen)


class StoredProgressTests(SupersedeProgressBase):
    def test_missing_progress_is_a_fresh_start(self):
        path = self.progress_path()
        self.assertFalse(path.exists())
        self.assertIsNone(supersede_closure._load_progress(self.store, self.session))
        task_id = self.replaced_candidate(70000, 70000)
        code, out = self.run_cli(execute=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.ended_ids(out), [task_id])

    def test_malformed_progress_is_a_fresh_start(self):
        path = self.progress_path()
        path.write_bytes(b'{not a progress cursor')
        self.assertIsNone(supersede_closure._load_progress(self.store, self.session))
        task_id = self.replaced_candidate(70001, 70001)
        code, out = self.run_cli(execute=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.ended_ids(out), [task_id])

    def test_unreadable_progress_is_a_fresh_start(self):
        path = self.progress_path()
        path.mkdir()
        self.addCleanup(path.rmdir)
        self.assertIsNone(supersede_closure._load_progress(self.store, self.session))
        task_id = self.replaced_candidate(70002, 70002)
        code, out = self.run_cli(execute=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.ended_ids(out), [task_id])


if __name__ == '__main__':
    unittest.main()
