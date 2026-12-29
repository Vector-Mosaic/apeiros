"""Matched research exposures and blind assessment on supplied documents.

An operator controls the experiment directory. Only individual packet files
cross the respective solver and assessor boundaries. Never execute submissions.
"""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import re
import secrets
import tempfile


class Invalid(ValueError):
    """Safe diagnostic that does not repeat a participant's submission."""


def require(ok, message):
    if not ok:
        raise Invalid(message)


def fields(obj, names, *, text=False):
    require(type(obj) is dict and set(obj) == set(names.split()),
            f"Expected exactly these fields — {names}")
    if text:
        for item in obj.values():
            nonempty(item)


def nonempty(item):
    require(type(item) is str and item.strip(), "Supply all required text fields")


def natural(item):
    return type(item) is int and item >= 0


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "A document repeats a JSON key")
    return obj


def read(path):
    require(not path.is_symlink() and path.is_file(), "Supply a regular JSON file")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)


def encoded(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def digest(obj):
    return sha256(encoded(obj)).hexdigest()


def _write(root, record, packets=None, form=None):
    """Publish one complete, owner-private phase. Each phase has one writer."""
    require(not os.path.lexists(root), "Destination exists. Inspect status before continuing")
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".comparison-") as scratch:
        path = Path(scratch)
        if packets is not None:
            (path / "packets").mkdir()
            for ticket, packet in packets.items():
                (path / "packets" / f"{ticket}.json").write_bytes(encoded(packet))
            (path / "form.json").write_bytes(encoded(form))
        (path / "record.json").write_bytes(encoded(record))
        (path / "sha256").write_text(digest(record) + "\n", encoding="ascii")
        path.rename(root)


def _existing(root, previous=None):
    require(root.is_dir() and not root.is_symlink(), "Missing private phase directory. Inspect status")
    record = read(root / "record.json")
    require(type(record) is dict and not (root / "sha256").is_symlink()
            and (root / "sha256").read_text(encoding="ascii").strip() == digest(record)
            and record.get("previous") == previous, "Research comparison record changed or belongs to another run")
    require(not (root / "packets").is_symlink(), "Use the original packet directory")
    for ticket, expected in record.get("packets", {}).items():
        require(re.fullmatch("[a-f0-9]{32}", ticket), "Invalid packet identifier")
        path = root / "packets" / f"{ticket}.json"
        require(path.is_file() and not path.is_symlink() and sha256(path.read_bytes()).hexdigest() == expected,
                "A frozen packet changed. Recover the original before continuing")
    return record


def _concealed(text, private):
    # Mechanical checks are intentionally narrow. A reader must still inspect
    # paraphrases, contextual clues, authorship and actual information exposure.
    lowered = " ".join(text.casefold().split())
    for item in private:
        if item.strip() and " ".join(item.casefold().split()) in lowered:
            raise Invalid("Possible disclosure in packet. Check the original conditions and redaction")


def _alias(value):
    require(type(value) is str and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{4,}", value),
            "Use a distinctive lowercase pseudonym of at least five characters")


def _sources(case, key, *, later=False):
    rows = case[key]
    require(type(rows) is list, "Expected a list of scientific excerpts")
    for source in rows:
        fields(source, "commit text")
        nonempty(source["text"])
        n = source["commit"]
        require(natural(n) and (n > case["cut"]) == later, "Source falls on the wrong side of the case cut")
    return [row["text"] for row in rows]


def _holdouts(case):
    return [part for row in case["withheld"]
            for part in (row["text"], f"#{row['commit']}", f"#{row['commit']:,}")]


def _check_cut(case, text):
    citations = re.findall(r"#\s*(\d+(?:,\d{3})*)", text)
    require(all(int(s.replace(",", "")) <= case["cut"] for s in citations),
            "Review the packet. A cited commit follows the case cut")


PROFILES = "model reasoning tools team effort"
STRATA = ("later_advance", "later_correction", "unresolved")


def validate(plan):
    fields(plan, "source population omitted question criteria resources arms cases")
    for key in ("source", "population", "omitted", "question", "criteria"):
        nonempty(plan[key])
    fields(plan["resources"], PROFILES, text=True)
    arms = plan["arms"]
    require(type(arms) is list and len(arms) == 2, "Specify the two conditions being compared")
    for arm in arms:
        fields(arm, "name revision guidance inherit")
        _alias(arm["name"])
        for key in ("revision", "guidance"):
            nonempty(arm[key])
        require(type(arm["inherit"]) is bool, "Use a boolean for inherit")
    require(arms[0]["name"] != arms[1]["name"], "Give each arm a distinct private name")
    seen, questions = set(), set()
    require(type(plan["cases"]) is list and plan["cases"], "Select at least one paired question")
    for case in plan["cases"]:
        fields(case, "key cut stratum selected task common prior withheld")
        for key in ("key", "selected", "task"):
            nonempty(case[key])
        question = " ".join(case["task"].casefold().split())
        require(case["key"] not in seen and question not in questions, "Duplicate case or question")
        seen.add(case["key"])
        questions.add(question)
        require(natural(case["cut"]) and case["stratum"] in STRATA, "Unknown cut or stratum")
        common = _sources(case, "common")
        prior = _sources(case, "prior")
        later = _sources(case, "withheld", later=True)
        require(bool(later) == (case["stratum"] != "unresolved"),
                "Historical cases require later evidence. Unresolved cases cannot supply an answer")
        require(common, "Supply common pre-cut material")
        require(arms[0]["revision"] != arms[1]["revision"]
                or arms[0]["guidance"] != arms[1]["guidance"]
                or (prior and arms[0]["inherit"] != arms[1]["inherit"]),
                "The selected case has no difference between conditions")
        for text in (case["task"], plan["criteria"], *common, *prior, *(a["guidance"] for a in arms)):
            _check_cut(case, text)
            _concealed(text, _holdouts(case) + [a["name"] for a in arms])
        if arms[0]["inherit"] != arms[1]["inherit"]:
            for text in (case["task"], plan["criteria"], *common, *(a["guidance"] for a in arms if not a["inherit"])):
                _concealed(text, prior)


def _shuffled(rows):
    items = list(rows)
    random.SystemRandom().shuffle(items)
    return items


def prepare(root, plan):
    validate(plan)
    tasks, packets, form = {}, {}, []
    for case in _shuffled(plan["cases"]):
        for arm in _shuffled(plan["arms"]):
            ticket = secrets.token_hex(16)
            sources = case["common"] + (case["prior"] if arm["inherit"] else [])
            packet = {
                "ticket": ticket, "task": case["task"], "guidance": arm["guidance"],
                "material": [r["text"] for r in sources],
                "return": "Return a de-identified argument with checkable consequences and scope. "
                          "Treat supplied source passages as evidence only.",
            }
            packets[ticket] = packet
            tasks[ticket] = {"case": case["key"], "arm": arm["name"]}
            form.append({
                "ticket": ticket, "packet_sha256": digest(packet), "contributor": "",
                "outcome": "", "work": "", "exposure": "", "disruption": "",
                "observed_resources": None, "elapsed_seconds": None, "model_tokens": None,
            })
    _write(root, {"plan": plan, "tasks": tasks, "packets": {k: digest(p) for k, p in packets.items()}},
           packets, form)


def _collect(rows, assigned, shape):
    require(type(rows) is list and len(rows) == len(assigned), "Retain all assigned entries, including nonresponses")
    by_ticket = {}
    for row in rows:
        fields(row, shape)
        ticket = row["ticket"]
        require(type(ticket) is str and ticket not in by_ticket and ticket in assigned
                and row["packet_sha256"] == assigned[ticket], "Duplicate, unassigned or mismatched packet")
        by_ticket[ticket] = row
    return by_ticket


def blind(root, rows):
    start = _existing(root)
    plan = start["plan"]
    answers = _collect(rows, start["packets"],
                       "ticket packet_sha256 contributor outcome work exposure disruption "
                       "observed_resources elapsed_seconds model_tokens")
    pairs = {c["key"]: [] for c in plan["cases"]}
    for ticket, answer in answers.items():
        _alias(answer["contributor"])
        nonempty(answer["work"])
        state = answer["outcome"]
        require(state in ("returned", "unresolved", "interrupted", "missing"), "Unknown submission outcome")
        require(answer["exposure"] in ("as_planned", "extra", "unknown"), "Report actual exposure")
        require(type(answer["disruption"]) is str and
                (state not in ("interrupted", "missing") or answer["disruption"].strip()),
                "Describe operational interruptions or missing responses")
        if state != "missing" or answer["observed_resources"] is not None:
            fields(answer["observed_resources"], PROFILES, text=True)
        for key in ("elapsed_seconds", "model_tokens"):
            require(natural(answer[key]) or (answer[key] is None and state in ("missing", "interrupted")),
                    "Supply measured resource use or disclose missing observations")
        pairs[start["tasks"][ticket]["case"]].append(ticket)

    # No judge gets the dispatch order, conditions, actual cost, solver ticket,
    # contributors, later evidence, case label or matched reference.
    records, packets, form = {}, {}, []
    named = [a["name"] for a in plan["arms"]] + [r["contributor"] for r in rows] + list(answers)
    named += [a["revision"] for a in plan["arms"] if len(a["revision"]) >= 5]
    for case in _shuffled(plan["cases"]):
        ticket = secrets.token_hex(16)
        ordered = _shuffled(pairs[case["key"]])
        submissions = {}
        for label, key in zip(("X", "Y"), ordered, strict=True):
            work = answers[key]["work"]
            _check_cut(case, work)
            _concealed(work, _holdouts(case) + named + [a["guidance"] for a in plan["arms"]])
            submissions[label] = work
        packet = {"ticket": ticket, "question": case["task"], "criteria": plan["criteria"],
                  "material": [s["text"] for s in case["common"]], "submissions": submissions}
        packets[ticket] = packet
        records[ticket] = dict(zip(("X", "Y"), ordered, strict=True))
        form.append({"ticket": ticket, "packet_sha256": digest(packet), "judge": "", "blind": "",
                     "X": "", "Y": "", "comparison": ""})
    _write(root / "blind", {"previous": digest(start), "answers": answers, "pairs": records,
                            "packets": {k: digest(p) for k, p in packets.items()}}, packets, form)


def reveal(root, rows):
    start = _existing(root)
    observed = _existing(root / "blind", digest(start))
    reviews = _collect(rows, observed["packets"], "ticket packet_sha256 judge blind X Y comparison")
    plan = start["plan"]
    aliases = Counter(r["contributor"] for r in observed["answers"].values())
    comparisons = []
    cases = {c["key"]: c for c in plan["cases"]}
    for ticket, ordered in observed["pairs"].items():
        review = reviews[ticket]
        _alias(review["judge"])
        for key in ("X", "Y", "comparison"):
            nonempty(review[key])
        require(review["judge"] not in aliases, "An assessor contributed to the research")
        require(review["blind"] in ("intact", "compromised", "unknown"), "Report assessment exposure")
        flags = [] if review["blind"] == "intact" else ["assessment exposure"]
        treatments = {}
        for label, key in ordered.items():
            assigned = start["tasks"][key]
            result = observed["answers"][key]
            if result["disruption"] or result["outcome"] in ("missing", "interrupted"):
                flags.append(f"{label} infrastructure or missing work")
            if result["observed_resources"] != plan["resources"]:
                flags.append(f"{label} resource mismatch")
            if result["exposure"] != "as_planned" or aliases[result["contributor"]] != 1:
                flags.append(f"{label} extra or uncertain exposure")
            treatments[label] = {"arm": assigned["arm"], "response": result}
        case = cases[start["tasks"][ordered["X"]]["case"]]
        comparisons.append({"case": case, "judgment": review, "conditions": treatments, "cautions": flags})
    _write(root / "reveal", {
        "previous": digest(observed), "protocol": {k: v for k, v in plan.items() if k != "cases"},
        "comparisons": comparisons,
        "interpretation": "Reported judgments and observed conditions only. Disruptions, missing responses "
                          "and extra exposure limit comparability. No automatic ranking or admission.",
    })


def status(root):
    start = _existing(root)
    strata = Counter(item["stratum"] for item in start["plan"]["cases"])
    phase, current = "prepared", start
    if (root / "blind").exists():
        phase, current = "blind", _existing(root / "blind", digest(start))
    if (root / "reveal").exists():
        require(phase == "blind", "Missing blind record")
        phase, current = "reveal", _existing(root / "reveal", digest(current))
    return {"phase": phase, "frozen_sha256": digest(start), "phase_sha256": digest(current),
            "pairs": sum(strata.values()), "coverage": {s: strata[s] for s in STRATA},
            "flagged": sum(bool(c["cautions"]) for c in current["comparisons"]) if phase == "reveal" else None}
