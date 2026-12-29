"""Offline rehearsals for ordered discoveries, failures, corrections and missing coverage."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

import observation
import protocol
from test_research_comparison import dump, invoke, packet_at, read


def example():
    return dict(
        study="observation", source="Protected working records at the stated cut", cut=541,
        roster_sha256="a" * 64, population="All selected assignments, including their successors",
        omissions="No other assignments", start_rule="Receipt of the release becoming effective",
        horizons_seconds=[60, 120, 180], criteria="Identify new valid consequences, lost assumptions and remaining gaps.",
        conditions="Shared leadership and resources across both groups",
        questions=[
            dict(assignment="work-reuse", question="Can this estimate handle the whole interval?",
                 baseline="The strict lower bound holds on a closed subinterval.", reference="anchor-506",
                 cluster="shared-lemma", condition="context-green"),
            dict(assignment="work-alternative", question="Can one change the representation?",
                 baseline="Only the initial expression is available.", reference="anchor-509",
                 cluster="shared-lemma", condition="context-green"),
            dict(assignment="work-missing", question="Does the alternative obstruction vanish?",
                 baseline="Known only on a finite set.", reference="anchor-513",
                 cluster="separate-lemma", condition="context-amber"),
        ])


def witness(minute, instant, reference, kind, text, actor="checker-coral", step="exact-revision-1"):
    return dict(utc=f"2026-01-01T00:{minute:02}:{instant}Z", reference=reference, origin="origin-blue",
                actor=actor, kind=kind, text=text, step=step)


def observations(root):
    form = read(root / "form.json")
    form.update(start_utc="2026-01-01T00:00:00Z", start_reference="start-receipt", evidence_sha256="b" * 64)
    for row in form["observations"]:
        row.update(through_utc="2026-01-01T00:03:00Z", contributors=["solver-green"],
                   exposure="as_planned", decisions="An earlier estimate reached the user of the step.")
        row["conditions"].update(model="model-hidden", helpers="Two helpers on interval estimates",
                                 information="External reference", competition="One competing calculation",
                                 outages="Brief handoff")
    active, partial, absent = form["observations"]
    active["events"] = [
        witness(0, "20", "record-611", "other", "A coefficient bound is proposed.", actor="origin-blue"),
        witness(1, "00", "record-621", "use", "A restricted estimate now follows.", actor="user-green"),
        witness(1, "00.000001", "record-634", "check", "The narrow band is independently checked."),
        witness(1, "01", "record-641", "other", "The endpoint claim fails, but the band survives."),
        witness(1, "15", "record-666", "check", "A different lemma is checked.", step="exact-revision-2"),
        witness(2, "58", "record-701", "use", "The different lemma leads to a strict improvement.",
                actor="user-green", step="exact-revision-2"),
    ]
    partial.update(through_utc="2026-01-01T00:01:15Z", exposure="extra",
                   decisions="The unexpected construction failed in the test.")
    partial["events"] = [witness(0, "27", "record-615", "other", "A counterexample invalidates the proposal.")]
    absent.update(through_utc=None, exposure="unknown", decisions="No records after the handoff.")
    return form


def judgments(root):
    form = read(root / "blind" / "form.json")
    for index, row in enumerate(form):
        packet = read(packet_at(root / "blind", row))
        count = len(packet["events"])
        row.update(judge=f"judge-lime-{index}", blind="intact", assessment="No independently established transfer.",
                   limitations="No universal conclusion is supported.")
        if count >= 3:
            row.update(assessment="A narrower band was established using the first step.",
                       transfers=[dict(check=3, use=2, finding="The restricted conclusion survives the objection.")])
        if count == 6:
            row["transfers"].insert(0, dict(check=5, use=6, finding="A second gain follows later."))
        if count == 0:
            row.update(judge=None, blind="unknown", assessment="No assessment was returned.")
    return form


class Observation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.parent = Path(folder.name)
        self.root = self.parent / "observed"
        self.plan = example()

    def test_end_to_end_unpaired_censored_and_delayed(self):
        summaries = [invoke("prepare", "--run", self.root, "--plan", dump(self.parent / "plan", self.plan))]
        visible = summaries[0]["data"]
        self.assertEqual((visible["assignments"], visible["clusters"], visible["conditions"]), (3, 2, 2))
        self.assertNotIn("pairs", visible)
        self.assertEqual(self.root.stat().st_mode & 0o077, 0)
        answers = observations(self.root)
        summaries.append(invoke("blind", "--run", self.root, "--answers", dump(self.parent / "answers", answers)))
        self.assertTrue(summaries[-1]["data"]["retrospective"])
        self.assertIn("reconstruction", str(summaries[-1]["warnings"]))
        reviews = judgments(self.root)
        self.assertEqual(len(reviews), 9)
        hidden = ("record-666", "user-green", "2026-01-01", "origin-blue", "anchor-506", "context-green",
                  "work-reuse", "shared-lemma", "exact-revision-1", "model-hidden", "solver-green")
        sizes = []
        for row in reviews:
            packet = read(packet_at(self.root / "blind", row))
            for secret in hidden:
                self.assertNotIn(secret, json.dumps(packet))
            if packet["question"] == self.plan["questions"][0]["question"]:
                sizes.append(len(packet["events"]))
                if sizes[-1] == 2:
                    self.assertNotIn("independently checked", str(packet))
                if sizes[-1] == 5:
                    self.assertNotIn("strict improvement", str(packet))
        self.assertEqual(sorted(sizes), [2, 5, 6])
        summaries.append(invoke("reveal", "--run", self.root, "--reviews", dump(self.parent / "reviews", reviews)))
        final = invoke("status", "--run", self.root)
        self.assertEqual(final["data"], summaries[-1]["data"])
        self.assertEqual(final["data"]["flagged_windows"], 6)
        self.assertEqual(final["data"]["frozen_sha256"], visible["frozen_sha256"])
        for secret in hidden:
            self.assertNotIn(secret, json.dumps(summaries + [final]))
        report = read(self.root / "reveal" / "record.json")
        self.assertEqual(report["previous"], summaries[1]["data"]["phase_sha256"])
        active = [r for r in report["windows"] if r["assignment"] == "work-reuse"]
        self.assertEqual([r["first_usable_us"] for r in active], [None, 60_000_001, 60_000_001])
        self.assertEqual([r["elapsed_us"] for r in active[-1]["transfers"]], [178_000_000, 60_000_001])
        partial = [r for r in report["windows"] if r["assignment"] == "work-alternative"]
        self.assertEqual([r["observed_us"] for r in partial], [60_000_000, 75_000_000, 75_000_000])
        self.assertIn("incomplete observation", partial[-1]["cautions"])
        self.assertIn("extra or uncertain exposure", partial[0]["cautions"])
        for row in report["windows"]:
            if row["assignment"] == "work-missing":
                self.assertIsNone(row["first_usable_us"])
                self.assertIsNone(row["observed_us"])
                self.assertIn("no independent judgment", row["cautions"])

    def test_plan_preserves_groups_and_cuts(self):
        cases = self.plan["questions"]
        for field, value in (("horizons_seconds", [1, 1]), ("horizons_seconds", [5, 2]),
                             ("horizons_seconds", [True]), ("questions", []), ("omissions", ""),
                             ("questions", cases + [cases[0]]), ("criteria", "Use #542"),
                             ("questions", [cases[0], dict(cases[1], condition="context-amber")]),
                             ("questions", [dict(cases[0], baseline="This uses context-green")])):
            with self.subTest(field=field), self.assertRaises(protocol.Invalid):
                observation.prepare(self.root, dict(self.plan, **{field: value}))
        self.assertFalse(self.root.exists())

    def test_timeline_missing_or_changed_or_exposed(self):
        observation.prepare(self.root, self.plan)
        form = observations(self.root)
        entries = form["observations"]
        for rows in (entries[1:], entries[1:] + [entries[1]], [dict(entries[0], packet_sha256="c"*64), *entries[1:]]):
            with self.assertRaises(protocol.Invalid):
                observation.blind(self.root, dict(form, observations=rows))
        for field, value in (("utc", "2025-12-31T23:59:59Z"), ("utc", "2026-01-01T00:08:01Z"),
                             ("utc", "2026-01-01T00:01:01Z"), ("utc", "2026-01-01T00:00:59"),
                             ("text", "Source solver-green"), ("text", "From context-amber"),
                             ("text", "See record-701"), ("reference", "record-641"), ("origin", "other-author")):
            bad = deepcopy(form)
            bad["observations"][0]["events"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(protocol.Invalid):
                observation.blind(self.root, bad)
        self.assertFalse((self.root / "blind").exists())

    def test_review_cannot_join_unrelated_steps_or_borrow_later_evidence(self):
        observation.prepare(self.root, self.plan)
        observation.blind(self.root, observations(self.root))
        reviews = judgments(self.root)
        full = next(i for i, r in enumerate(reviews) if len(r["transfers"]) == 2)
        middle = next(i for i, r in enumerate(reviews) if len(r["transfers"]) == 1)
        for field, value in (("judge", "origin-blue"), ("judge", "solver-green"), ("judge", None),
                             ("limitations", ""),
                             ("transfers", [dict(check=5, use=2, finding="Different step")]),
                             ("transfers", [dict(check=5, use=6, finding="Later evidence")]),
                             ("transfers", [dict(check=3, use=1, finding="Only a report")]),
                             ("transfers", [dict(check=True, use=2, finding="Invalid index")])):
            bad = deepcopy(reviews)
            bad[middle][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(protocol.Invalid):
                observation.reveal(self.root, bad)
        with self.assertRaises(protocol.Invalid):
            observation.reveal(self.root, reviews[:-1])
        self.assertFalse((self.root / "reveal").exists())
        # A later correction may invalidate earlier findings. Never carry
        # votes from one horizon forward or infer a gain from two labels.
        reviews[full].update(transfers=[], assessment="The comparison is invalid after a correction.")
        observation.reveal(self.root, reviews)
        windows = read(self.root / "reveal" / "record.json")["windows"]
        self.assertIsNone(next(r for r in windows if r["review"] == reviews[full])["first_usable_us"])

    def test_uncertain_authorship_and_shared_assessor_are_visible(self):
        observation.prepare(self.root, self.plan)
        form = observations(self.root)
        form["observations"][1]["events"][0].update(step=None, actor=None, origin=None)
        bad = deepcopy(form)
        bad["observations"][0]["events"][1]["origin"] = None
        with self.assertRaises(protocol.Invalid):
            observation.blind(self.root, bad)
        observation.blind(self.root, form)
        reviews = judgments(self.root)
        for row in reviews:
            if row["judge"] is not None:
                row["judge"] = "review-cobalt"
        observation.reveal(self.root, reviews)
        windows = read(self.root / "reveal" / "record.json")["windows"]
        for row in windows:
            if row["assignment"] == "work-alternative":
                self.assertIn("incomplete attribution", row["cautions"])
                self.assertIn("same assessor across related horizons", row["cautions"])

    def test_no_self_application_and_frozen_bytes_survive_review(self):
        observation.prepare(self.root, self.plan)
        form = observations(self.root)
        form["observations"][0]["events"][1]["actor"] = "origin-blue"
        observation.blind(self.root, form)
        reviews = judgments(self.root)
        with self.assertRaises(protocol.Invalid):
            observation.reveal(self.root, reviews)
        path = packet_at(self.root / "blind", reviews[0])
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(protocol.Invalid):
            observation.status(self.root, protocol._existing(self.root))
