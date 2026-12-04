"""#2087 (slice R2): the TUI timeline rows a dispute-ruling claim as a
DISPUTE event with the dispute entry state, never as a formal REVIEW claim.

Pure task_events tests over record dicts; the base record, claims and dispute
entries come from the shared module-level helpers of
test_dispute_ruling_claim_readers (loaded by plain module name).
"""

import unittest

import test_dispute_ruling_claim_readers as readers

from llmtool import chat_tui_events
from llmtool.chat_tui_events import task_events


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


_UNKNOWN_TEXT = ("review claim of unknown kind or version "
                 "(not read; not shown as a review or dispute claim)")


def _claim_events(record):
    return [event for event in task_events(record)
            if event["kind"] in ("REVIEW", "DISPUTE")
            or event["text"] == _UNKNOWN_TEXT]


class TestClaimKindFromReviewClassify2680(unittest.TestCase):
    """#2680: _other_events and _dispute_entry_state take the claim kind and
    version from review_classify. A stored-shape claim reads as before; a
    claim the Task store would reject is unknown and gives neither a REVIEW
    nor a DISPUTE row (nor a dispute entry state)."""

    def _formal_record(self, **changes):
        record, digest = readers._base_task_record()
        claim = readers._formal_claim(digest)
        claim.update(changes)
        record["review_dispatch_claim"] = [claim]
        return record, claim

    def test_formal_and_security_kinds_are_review_rows(self):
        for review_kind, version in (("formal", 1), ("security", 91)):
            with self.subTest(review_kind=review_kind):
                record, claim = self._formal_record(review_kind=review_kind,
                                                    version=version)
                claim["updated_at"] = readers.STAMP_2
                base = ("review claim PR #" + str(readers.PR) + " v" + str(version)
                        + " " + claim["state"] + ", reviewer task "
                        + readers.FORMAL_REVIEWER)
                self.assertEqual(
                    sorted((event["kind"], event["text"], event["time"])
                           for event in _claim_events(record)),
                    sorted([("REVIEW", base + " (claimed)", claim["claimed_at"]),
                            ("REVIEW", base + " (updated)", claim["updated_at"])]))

    def test_unknown_formal_shapes_are_not_review_rows(self):
        cases = (("unkinded at the security boundary", None, 91),
                 ("unrecognised review_kind", "other", 1),
                 ("bool version", None, True),
                 ("text version", None, "1"),
                 ("version zero", "formal", 0),
                 ("version above the range", "formal", 10000))
        for label, review_kind, version in cases:
            with self.subTest(label):
                record, claim = self._formal_record(version=version)
                claim.pop("review_kind", None)
                if review_kind is not None:
                    claim["review_kind"] = review_kind
                events = _claim_events(record)
                self.assertEqual(
                    [(event["kind"], event["text"], event["time"]) for event in events],
                    [("UNKNOWN", _UNKNOWN_TEXT, None)])

    def test_missing_version_is_not_a_review_row(self):
        record, claim = self._formal_record()
        claim.pop("version")
        claim.pop("review_kind", None)
        self.assertEqual([event["kind"] for event in _claim_events(record)],
                         ["UNKNOWN"])

    def test_unknown_ruling_shapes_are_not_dispute_rows(self):
        def other_purpose(claim):
            claim["purpose"] = "other"

        def with_review_kind(claim):
            claim["review_kind"] = "formal"

        def unknown_reviewer(claim):
            claim["reviewer"] = "unlisted-reviewer"

        def bool_version(claim):
            claim["version"] = True

        def no_dispute(claim):
            claim.pop("dispute")

        for change in (other_purpose, with_review_kind, unknown_reviewer,
                       bool_version, no_dispute):
            with self.subTest(change.__name__):
                record, claim = _ruling_record("COMPLETED", "RULED")
                change(claim)
                record["review_disputes"] = [_entry(claim, "RULED")]
                events = _claim_events(record)
                self.assertEqual(
                    [(event["kind"], event["text"]) for event in events],
                    [("UNKNOWN", _UNKNOWN_TEXT)])
                for event in task_events(record):
                    self.assertNotIn(readers.ARBITER_REVIEWER, event["text"])

    def test_dispute_entry_state_of_a_stored_ruling_claim(self):
        record, claim = _ruling_record("COMPLETED", "RULED")
        self.assertEqual(chat_tui_events._dispute_entry_state(record, claim), "RULED")

    def test_dispute_entry_state_needs_a_known_ruling_claim(self):
        def other_purpose(claim):
            claim["purpose"] = "other"

        def bool_version(claim):
            claim["version"] = True

        def text_version(claim):
            claim["version"] = str(claim["version"])

        def not_a_ruling(claim):
            for key in ("purpose", "dispute", "reviewer"):
                claim.pop(key)

        for change in (other_purpose, bool_version, text_version, not_a_ruling):
            with self.subTest(change.__name__):
                record, claim = _ruling_record("COMPLETED", "RULED")
                change(claim)
                # The entry names the changed claim exactly, so only the
                # claim's kind and version can make the state UNKNOWN.
                record["review_disputes"] = [_entry(claim, "RULED")]
                self.assertEqual(
                    chat_tui_events._dispute_entry_state(record, claim), "UNKNOWN")
        self.assertEqual(chat_tui_events._dispute_entry_state({}, None), "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
