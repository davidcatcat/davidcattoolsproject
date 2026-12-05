"""#2087 (slice R2): the TUI timeline rows a dispute-ruling claim as a
DISPUTE event with the dispute entry state, never as a formal REVIEW claim.

Pure task_events tests over record dicts; the base record, claims and dispute
entries come from the shared module-level helpers of
test_dispute_ruling_claim_readers (loaded by plain module name).
"""

import unittest

import test_dispute_ruling_claim_readers as readers

from llmtool import review_classify
from llmtool.chat_tui_events import _dispute_entry_state, task_events
from llmtool.chat_tui_task import UNKNOWN


def _entry(claim, state):
    entry = readers._dispute_entry()
    entry["state"] = state
    entry["arbiter_claim"] = {"reviewer_task": claim["reviewer_task"],
                              "version": claim["version"]}
    return entry


def _ruling_record(state, entry_state, reviewer="codex-reviewer"):
    record, digest = readers._base_task_record()
    claim = readers._arbiter_claim(digest, state=state, reviewer=reviewer)
    record["review_dispatch_claim"] = [claim]
    record["review_disputes"] = [_entry(claim, entry_state)]
    return record, claim


class TestDisputeClaimTimeline(unittest.TestCase):

    def test_ruling_claims_are_dispute_rows(self):
        cases = (("DISPATCHED", "claude-reviewer", "SUPERSEDED"),
                 ("COMPLETED", "codex-reviewer", "RULED"),
                 ("CLAIMED", "codex-reviewer", "OPEN"))
        for state, reviewer, entry_state in cases:
            with self.subTest(state=state, reviewer=reviewer, entry=entry_state):
                record, claim = _ruling_record(state, entry_state, reviewer=reviewer)
                base = ("dispute arbiter claim PR #" + str(readers.PR) + " finding "
                        + claim["dispute"]["finding_id"] + " v" + str(claim["version"])
                        + " " + state + ", reviewer task " + claim["reviewer_task"]
                        + " (dispute " + entry_state + "; not a formal review)")
                pairs = {event["text"].rsplit(" ", 1)[-1]: (event["kind"], event["time"])
                         for event in task_events(record)
                         if event["text"].startswith(base + " ")}
                self.assertEqual(pairs, {
                    "(claimed)": ("DISPUTE", claim["claimed_at"]),
                    "(updated)": ("DISPUTE", claim["updated_at"])})
                for event in task_events(record):
                    if event["kind"] == "REVIEW":
                        self.assertNotIn(readers.ARBITER_REVIEWER, event["text"])

    def test_dispatched_superseded_tail(self):
        record, _ = _ruling_record("DISPATCHED", "SUPERSEDED",
                                   reviewer="claude-reviewer")
        tail = ("DISPATCHED, reviewer task " + readers.ARBITER_REVIEWER
                + " (dispute SUPERSEDED; not a formal review)")
        dispute_texts = [event["text"] for event in task_events(record)
                         if event["kind"] == "DISPUTE"]
        self.assertEqual(len(dispute_texts), 2)
        self.assertTrue(all(tail in text for text in dispute_texts))

    def test_ruling_outcome_never_shown(self):
        record, claim = _ruling_record("COMPLETED", "RULED")
        result = claim["review_result"]
        for event in task_events(record):
            self.assertNotIn(result["review_text"], event["text"])
            self.assertNotIn(result["outcome"], event["text"])

    def test_entry_state_fail_closed(self):
        record, digest = readers._base_task_record()
        claim = readers._arbiter_claim(digest)
        cases = (("no matching entry", [readers._dispute_entry()]),
                 ("two matching entries", [_entry(claim, "OPEN"),
                                           _entry(claim, "RULED")]),
                 ("review_disputes not a list", readers._dispute_entry()))
        for label, disputes in cases:
            with self.subTest(label=label):
                record["review_dispatch_claim"] = [claim]
                record["review_disputes"] = disputes
                dispute_events = [event for event in task_events(record)
                                  if event["kind"] == "DISPUTE"]
                self.assertTrue(dispute_events)
                for event in dispute_events:
                    self.assertIn("(dispute UNKNOWN; not a formal review)",
                                  event["text"])

    def test_formal_claim_unchanged(self):
        for with_legacy_entry in (False, True):
            with self.subTest(legacy_entry=with_legacy_entry):
                record, digest = readers._base_task_record()
                claim = readers._formal_claim(digest)
                claim["updated_at"] = readers.STAMP_2
                record["review_dispatch_claim"] = [claim]
                if with_legacy_entry:
                    record["review_disputes"] = [readers._dispute_entry()]
                base = ("review claim PR #" + str(readers.PR) + " v1 "
                        + claim["state"] + ", reviewer task "
                        + readers.FORMAL_REVIEWER)
                events = task_events(record)
                review = [event for event in events if event["kind"] == "REVIEW"]
                self.assertEqual(
                    sorted((event["text"], event["time"]) for event in review),
                    sorted([(base + " (claimed)", claim["claimed_at"]),
                            (base + " (updated)", claim["updated_at"])]))
                self.assertNotIn("DISPUTE", [event["kind"] for event in events])


def _claim_events(record):
    """Events of the review_dispatch_claim items only (by their reviewer-task text)."""
    return [event for event in task_events(record)
            if event["kind"] in ("REVIEW", "DISPUTE", UNKNOWN)
            and "reviewer task" in event["text"]]


class TestReadersTakeKindAndVersionFromReviewClassify(unittest.TestCase):
    """#2680: _other_events and _dispute_entry_state take every claim kind and
    version from review_classify; a claim it answers unknown for builds no REVIEW
    or DISPUTE row and finds no dispute entry."""

    def _formal(self, **changes):
        record, digest = readers._base_task_record()
        claim = readers._formal_claim(digest)
        claim.pop("review_kind", None)
        claim.update(changes)
        record["review_dispatch_claim"] = [claim]
        return record, claim

    def test_recognised_claims_behave_as_before(self):
        cases = (("formal, no kind, v90", {"version": 90}, "v90"),
                 ("formal kind, v91", {"review_kind": "formal", "version": 91}, "v91"),
                 ("security kind, v91", {"review_kind": "security", "version": 91}, "v91"))
        for label, changes, shown in cases:
            with self.subTest(label):
                record, claim = self._formal(**changes)
                self.assertNotEqual(review_classify.classify_item_kind(claim),
                                    review_classify.UNKNOWN)
                events = _claim_events(record)
                self.assertTrue(events)
                for event in events:
                    self.assertEqual(event["kind"], "REVIEW")
                    self.assertTrue(event["text"].startswith(
                        "review claim PR #" + str(readers.PR) + " " + shown + " "
                        + claim["state"] + ", reviewer task "
                        + readers.FORMAL_REVIEWER), event["text"])

    def test_no_kind_at_version_91_is_now_unknown(self):
        # The one listed visible change: the old code showed a REVIEW row "v91".
        for version in (91, 120):
            with self.subTest(version=version):
                record, claim = self._formal(version=version)
                self.assertEqual(review_classify.classify_item_kind(claim),
                                 review_classify.UNKNOWN)
                events = _claim_events(record)
                self.assertTrue(events)
                for event in events:
                    self.assertEqual(event["kind"], UNKNOWN)
                    self.assertNotIn(" v" + str(version), event["text"])
                    self.assertIn(readers.FORMAL_REVIEWER, event["text"])

    def test_unknown_version_builds_no_review_row(self):
        cases = (("bool version", {"version": True}),
                 ("text version", {"version": "1"}),
                 ("missing version", {"version": None}),
                 ("formal kind, version 0", {"review_kind": "formal", "version": 0}),
                 ("security kind, text version",
                  {"review_kind": "security", "version": "91"}),
                 ("unknown review_kind", {"review_kind": "other", "version": 1}))
        for label, changes in cases:
            with self.subTest(label):
                record, claim = self._formal(**changes)
                if changes.get("version", 1) is None:
                    claim.pop("version")
                events = _claim_events(record)
                self.assertTrue(events)
                for event in events:
                    self.assertEqual(event["kind"], UNKNOWN)
                    self.assertNotIn("review claim PR #", event["text"])
                    self.assertNotIn("dispute arbiter claim", event["text"])

    def _broken_rulings(self, claim):
        wrong_purpose = dict(claim, purpose="other")
        with_kind = dict(claim, review_kind="formal")
        bool_version = dict(claim, version=True)
        no_dispute = dict(claim)
        no_dispute.pop("dispute")
        return (("wrong purpose", wrong_purpose), ("purpose and kind", with_kind),
                ("bool version", bool_version), ("no dispute", no_dispute))

    def test_broken_ruling_shape_builds_no_dispute_row(self):
        record, claim = _ruling_record("COMPLETED", "RULED")
        self.assertEqual(review_classify.classify_item_kind(claim),
                         review_classify.KIND_RULING)
        for label, broken in self._broken_rulings(claim):
            with self.subTest(label):
                self.assertEqual(review_classify.classify_item_kind(broken),
                                 review_classify.UNKNOWN)
                record["review_dispatch_claim"] = [broken]
                events = _claim_events(record)
                self.assertTrue(events)
                for event in events:
                    self.assertEqual(event["kind"], UNKNOWN)
                    self.assertNotIn("dispute arbiter claim", event["text"])
                    self.assertNotIn("RULED", event["text"])

    def test_dispute_entry_state_needs_a_recognised_ruling(self):
        record, claim = _ruling_record("COMPLETED", "RULED")
        self.assertEqual(_dispute_entry_state(record, claim), "RULED")
        for label, broken in self._broken_rulings(claim):
            with self.subTest(label):
                # The entry still names the claim's reviewer task and raw version.
                record["review_disputes"] = [_entry(broken, "RULED")]
                self.assertEqual(_dispute_entry_state(record, broken), UNKNOWN)
        formal_record, formal = self._formal(version=1)
        formal_record["review_disputes"] = [_entry(formal, "OPEN")]
        self.assertEqual(_dispute_entry_state(formal_record, formal), UNKNOWN)


if __name__ == "__main__":
    unittest.main()
