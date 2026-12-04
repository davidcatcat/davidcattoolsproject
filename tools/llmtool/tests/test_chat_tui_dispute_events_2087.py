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
    """The "(claimed)" events of the review_dispatch_claim field."""
    return [event for event in task_events(record)
            if event["kind"] in ("REVIEW", "DISPUTE", "UNKNOWN")
            and event["text"].endswith(" (claimed)")]


class TestClaimKindFromReviewClassify(unittest.TestCase):
    """#2680: both readers take a claim's kind and version from review_classify."""

    def test_dispute_entry_state_recognised_ruling_claim(self):
        for entry_state in ("OPEN", "RULED", "DEFERRED", "WITHDRAWN", "SUPERSEDED"):
            with self.subTest(entry=entry_state):
                record, claim = _ruling_record("COMPLETED", entry_state)
                self.assertEqual(review_classify.classify_item_kind(claim),
                                 review_classify.KIND_RULING)
                self.assertEqual(_dispute_entry_state(record, claim), entry_state)

    def test_dispute_entry_state_unknown_claim_is_unknown(self):
        def other_purpose(claim):
            claim["purpose"] = "other_purpose"

        def with_kind(claim):
            claim["review_kind"] = "formal"

        def no_dispute(claim):
            del claim["dispute"]

        def formal(claim):
            del claim["purpose"]
            claim["review_kind"] = "formal"

        for label, change in (("other purpose", other_purpose),
                              ("purpose with review_kind", with_kind),
                              ("no dispute block", no_dispute),
                              ("formal claim", formal)):
            with self.subTest(label=label):
                record, claim = _ruling_record("COMPLETED", "RULED")
                change(claim)
                # The dispute entry still names this reviewer task and version.
                self.assertEqual(record["review_disputes"][0]["arbiter_claim"],
                                 {"reviewer_task": claim["reviewer_task"],
                                  "version": claim["version"]})
                self.assertNotEqual(review_classify.classify_item_kind(claim),
                                    review_classify.KIND_RULING)
                self.assertEqual(_dispute_entry_state(record, claim), "UNKNOWN")

    def test_recognised_review_claims_unchanged(self):
        cases = (("formal, no kind, v1", None, 1),
                 ("formal kind, v2", "formal", 2),
                 ("security kind, v91", "security", 91),
                 ("no kind, v90", None, 90))
        for label, review_kind, version in cases:
            with self.subTest(label=label):
                record, digest = readers._base_task_record()
                claim = readers._formal_claim(digest)
                claim.pop("review_kind", None)
                if review_kind is not None:
                    claim["review_kind"] = review_kind
                claim["version"] = version
                record["review_dispatch_claim"] = [claim]
                self.assertTrue(review_classify.is_known(
                    review_classify.classify_item_kind(claim)))
                text = ("review claim PR #" + str(readers.PR) + " v" + str(version)
                        + " " + claim["state"] + ", reviewer task "
                        + readers.FORMAL_REVIEWER + " (claimed)")
                events = _claim_events(record)
                self.assertEqual([(e["kind"], e["text"]) for e in events],
                                 [("REVIEW", text)])

    def test_unkinded_claim_at_version_91_is_now_unknown(self):
        # The one listed visible change: the old reader showed a REVIEW row.
        for version in (91, 92, 500):
            with self.subTest(version=version):
                record, digest = readers._base_task_record()
                claim = readers._formal_claim(digest)
                claim.pop("review_kind", None)
                claim["version"] = version
                record["review_dispatch_claim"] = [claim]
                self.assertEqual(review_classify.classify_item_kind(claim),
                                 review_classify.UNKNOWN)
                events = _claim_events(record)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["kind"], "UNKNOWN")
                self.assertEqual(
                    events[0]["text"],
                    "review claim of unknown kind PR #" + str(readers.PR) + " "
                    + claim["state"] + ", reviewer task " + readers.FORMAL_REVIEWER
                    + " (not classified) (claimed)")
                self.assertNotIn(" v" + str(version), events[0]["text"])

    def test_unknown_claims_get_no_review_or_dispute_row(self):
        def ruling_other_purpose(digest):
            claim = readers._arbiter_claim(digest)
            claim["purpose"] = "other_purpose"
            return claim

        def ruling_with_kind(digest):
            claim = readers._arbiter_claim(digest)
            claim["review_kind"] = "formal"
            return claim

        def formal_other_kind(digest):
            claim = readers._formal_claim(digest)
            claim["review_kind"] = "other_kind"
            return claim

        def formal_text_version(digest):
            claim = readers._formal_claim(digest)
            claim.pop("review_kind", None)
            claim["version"] = "1"
            return claim

        for label, build in (("ruling, other purpose", ruling_other_purpose),
                             ("ruling with review_kind", ruling_with_kind),
                             ("unrecognised review_kind", formal_other_kind),
                             ("version not an int", formal_text_version)):
            with self.subTest(label=label):
                record, digest = readers._base_task_record()
                claim = build(digest)
                record["review_dispatch_claim"] = [claim]
                record["review_disputes"] = [_entry(claim, "OPEN")]
                self.assertEqual(review_classify.classify_item_kind(claim),
                                 review_classify.UNKNOWN)
                events = _claim_events(record)
                self.assertTrue(events)
                for event in events:
                    self.assertEqual(event["kind"], "UNKNOWN")
                    self.assertTrue(event["text"].startswith(
                        "review claim of unknown kind PR #"))
                    self.assertNotIn("dispute arbiter", event["text"])
                    self.assertNotIn("(dispute ", event["text"])
                    self.assertNotIn(" v" + str(claim["version"]), event["text"])
                kinds = [event["kind"] for event in task_events(record)]
                self.assertNotIn("REVIEW", kinds)
                self.assertNotIn("DISPUTE", kinds)


if __name__ == "__main__":
    unittest.main()
