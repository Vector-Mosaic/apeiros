"""Operator replay, exposure controls and an independent finite arithmetic exercise."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import protocol


HERE = Path(__file__).resolve().parent
PLAN = HERE / "example.json"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def packet_at(root, row):
    return root / "packets" / (row["ticket"] + ".json")


def invoke(*args, code=0):
    result = subprocess.run([sys.executable, "-B", HERE / "compare.py", *args, "--format", "json"],
                            text=True, capture_output=True, check=False)
    if result.returncode != code:
        raise AssertionError((result.returncode, result.stdout, result.stderr))
    return json.loads(result.stdout)


def fill_answers(root, plan):
    """Prewritten examples for a mechanical replay. No provider or researcher."""
    answers = read(root / "form.json")
    for i, row in enumerate(answers):
        packet = read(packet_at(root, row))
        row.update(contributor=f"solver-{i}", outcome="unresolved", exposure="as_planned",
                   observed_resources=dict(plan["resources"]), elapsed_seconds=90, model_tokens=0,
                   work="The proposed estimate remains unresolved.")
    return answers


def fill_reviews(blind):
    reviews = read(blind / "form.json")
    for i, row in enumerate(reviews):
        packet = read(packet_at(blind, row))
        assessment = "No resolving estimate supplied."
        row.update(judge=f"assessor-{i}", blind="intact", X=assessment, Y=assessment,
                   comparison="No distinguishable difference in these replayed responses.")
    return reviews


class Comparison(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "trial"
        self.plan = read(PLAN)

    def test_runbook_replay(self):
        result = invoke("prepare", "--run", self.root, "--plan", PLAN)
        self.assertEqual(result["data"]["phase"], "prepared")
        self.assertEqual(result["data"]["coverage"], {
            "later_advance": 1, "later_correction": 1, "unresolved": 2,
        })
        self.assertEqual(self.root.stat().st_mode & 0o077, 0)
        by_task = {c["task"]: c for c in self.plan["cases"]}
        received = Counter()
        answers = fill_answers(self.root, self.plan)
        self.assertEqual(len(answers), 8)
        for row in answers:
            path = packet_at(self.root, row)
            packet = read(path)
            self.assertEqual(set(packet), {"ticket", "task", "material", "guidance", "return"})
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), row["packet_sha256"])
            case = by_task[packet["task"]]
            inherited = len(packet["material"]) > len(case["common"])
            shown = case["common"] + (case["prior"] if inherited else [])
            self.assertEqual(packet["material"], [s["text"] for s in shown])
            received[packet["task"], inherited] += 1
        self.assertEqual(received, Counter((q, b) for q in by_task for b in (True, False)))
        answer_file = dump(self.home / "answers.json", answers)
        result2 = invoke("blind", "--run", self.root, "--answers", answer_file)
        self.assertEqual(result2["data"]["phase"], "blind")
        blind = self.root / "blind"
        reviews = fill_reviews(blind)
        self.assertFalse((self.root / "reveal").exists())
        self.assertEqual(len(reviews), 4)
        hidden = [row[k] for row in answers for k in ("ticket", "contributor")]
        hidden += [arm[k] for arm in self.plan["arms"] for k in ("name", "guidance", "revision")]
        hidden += [row["text"] for c in by_task.values() for row in c["withheld"] + c["prior"]]
        for row in reviews:
            path = packet_at(blind, row)
            packet = read(path)
            self.assertEqual(set(packet), {"ticket", "question", "material", "criteria", "submissions"})
            self.assertEqual(set(packet["submissions"]), {"X", "Y"})
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), row["packet_sha256"])
            self.assertEqual(packet["material"], [s["text"] for s in by_task[packet["question"]]["common"]])
            for phrase in hidden:
                self.assertNotIn(phrase, path.read_text(encoding="utf-8"))
        review_file = dump(self.home / "reviews.json", reviews)
        final = invoke("reveal", "--run", self.root, "--reviews", review_file)
        current = invoke("status", "--run", self.root)["data"]
        self.assertEqual(final["data"], current)
        self.assertEqual(current["phase"], "reveal")
        self.assertEqual(current["flagged"], 0)
        self.assertEqual(current["frozen_sha256"], result["data"]["frozen_sha256"])
        for phrase in hidden:
            self.assertNotIn(phrase, json.dumps([result, result2, final, current]))
        report = read(self.root / "reveal" / "record.json")
        self.assertEqual(report["previous"], result2["data"]["phase_sha256"])
        self.assertEqual(len(report["comparisons"]), 4)
        for pair in report["comparisons"]:
            self.assertEqual(pair["case"], by_task[pair["case"]["task"]])
            self.assertIn(pair["judgment"], reviews)
            self.assertNotIn("score", pair)
            packet = read(packet_at(blind, pair["judgment"]))
            self.assertEqual({a["arm"] for a in pair["conditions"].values()},
                             {a["name"] for a in self.plan["arms"]})
            for label, result in pair["conditions"].items():
                self.assertEqual(result["response"]["work"], packet["submissions"][label])
                solver = read(packet_at(self.root, result["response"]))
                self.assertEqual(solver["task"], packet["question"])
                inherited = len(solver["material"]) > len(packet["material"])
                self.assertEqual(inherited, result["arm"] == "condition-cedar")

    def test_selection_coverage_and_chronology(self):
        case = self.plan["cases"][0]
        for key, value in (
            ("common", case["withheld"]),
            ("prior", [{"commit": case["cut"] + 1, "text": "Future question"}]),
            ("withheld", case["common"]),
            ("task", "Consult #1,001"),
            ("task", "Consult # 11"),
            ("task", case["withheld"][0]["text"]),
            ("task", case["prior"][0]["text"]),
            ("selected", " "),
            ("stratum", "unresolved"),
        ):
            bad = deepcopy(self.plan)
            bad["cases"][0][key] = value
            with self.subTest(key=key), self.assertRaises(protocol.Invalid):
                protocol.prepare(self.root, bad)
        bad = deepcopy(self.plan)
        bad["cases"].append(dict(case, key="other"))
        with self.assertRaises(protocol.Invalid):
            protocol.prepare(self.root, bad)
        self.assertFalse(self.root.exists())
        self.plan["cases"] = [case]
        result = invoke("prepare", "--run", self.root, "--plan", dump(self.home / "one", self.plan))
        self.assertIn("unresolved", str(result["warnings"]))

    def test_cannot_discard_nonresponses_or_leak_conditions(self):
        protocol.prepare(self.root, self.plan)
        rows = fill_answers(self.root, self.plan)
        for bad in (
            rows[1:],
            rows[1:] + [rows[1]],
            rows[1:] + [dict(rows[0], packet_sha256="other")],
            rows[1:] + [dict(rows[0], extra="unsafe")],
            rows[1:] + [dict(rows[0], outcome="missing")],
            rows[1:] + [dict(rows[0], work="from condition-copper")],
            rows[1:] + [dict(rows[0], work="Cf. # 12")],
            rows[1:] + [dict(rows[0], work="sent by solver-2")],
            rows[1:] + [dict(rows[0], work=rows[2]["ticket"])],
        ):
            with self.assertRaises(protocol.Invalid):
                protocol.blind(self.root, bad)
        self.assertFalse((self.root / "blind").exists())
        with self.assertRaises(protocol.Invalid):
            protocol.reveal(self.root, [])
        rows[0]["work"] = f"$(touch {self.home / 'side-effect'})"
        rows[1].update(outcome="missing", work="No submission.", observed_resources=None,
                       disruption="Delivery failed", elapsed_seconds=None, model_tokens=None)
        rows[2].update(exposure="unknown", outcome="interrupted", disruption="Interrupted")
        rows[3]["observed_resources"]["team"] = "extra help"
        rows[4]["contributor"] = rows[0]["contributor"]
        protocol.blind(self.root, rows)
        self.assertFalse((self.home / "side-effect").exists())
        reviews = fill_reviews(self.root / "blind")
        for bad in (reviews[1:], reviews[1:] + [dict(reviews[0], judge=rows[0]["contributor"])],
                    reviews[1:] + [dict(reviews[0], X="")]):
            with self.assertRaises(protocol.Invalid):
                protocol.reveal(self.root, bad)
        self.assertFalse((self.root / "reveal").exists())
        reviews[1]["blind"] = "compromised"
        protocol.reveal(self.root, reviews)
        pairs = read(self.root / "reveal" / "record.json")["comparisons"]
        comments = " ".join(flag for item in pairs for flag in item["cautions"])
        for phrase in ("infrastructure", "resource mismatch", "uncertain exposure", "assessment exposure"):
            self.assertIn(phrase, comments)
        self.assertGreater(protocol.status(self.root)["flagged"], 0)

    def test_fail_closed_on_tamper_or_missing_input_without_echoing_answers(self):
        protocol.prepare(self.root, self.plan)
        with self.assertRaises(protocol.Invalid):
            protocol.prepare(self.root, self.plan)
        rows = fill_answers(self.root, self.plan)
        bad = self.home / "repeated.json"
        bad.write_text('{"work":"untrusted-fragment","work":"duplicate"}', encoding="utf-8")
        response = invoke("blind", "--run", self.root, "--answers", bad, code=2)
        self.assertNotIn("untrusted-fragment", str(response))
        self.assertEqual(response["status"], "error")
        path = packet_at(self.root, rows[0])
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        with self.assertRaises(protocol.Invalid):
            protocol.blind(self.root, rows)
        path.write_bytes(original)
        protocol.blind(self.root, rows)
        record = self.root / "blind" / "record.json"
        changed = read(record)
        changed["answers"][rows[1]["ticket"]]["work"] = "altered"
        dump(record, changed)
        with self.assertRaises(protocol.Invalid):
            protocol.reveal(self.root, fill_reviews(self.root / "blind"))
