"""Private, unpaired observation of scientific changes on real assignments.

Inputs come from the operator. A reader identifies the substantive checks
and actual applications. The clock and coverage are computed from those
judgments. Neither an event label nor a time can establish a theorem.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import secrets

import protocol as p


def _utc(value):
    p.require(type(value) is str and re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value),
        "Use a UTC time with seconds, optional microseconds and a final Z")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise p.Invalid("Invalid UTC date or time") from None


def _sha(value):
    p.require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value),
              "Use a lowercase SHA-256 digest of the protected input")


def _record_ref(value):
    p.require(type(value) is str and len(value.strip()) >= 5, "Give each source a distinctive private reference")


def _freeze_questions(plan):
    p.fields(plan, "study source cut roster_sha256 population omissions start_rule horizons_seconds "
                    "criteria conditions questions")
    p.require(plan["study"] == "observation" and p.natural(plan["cut"]), "Invalid observation study or cut")
    _sha(plan["roster_sha256"])
    for key in ("source", "population", "omissions", "start_rule", "criteria", "conditions"):
        p.nonempty(plan[key])
    horizons = plan["horizons_seconds"]
    p.require(type(horizons) is list and horizons and all(p.natural(i) and i > 0 for i in horizons)
              and sorted(set(horizons)) == horizons, "Set strictly increasing horizons in whole seconds")
    questions = plan["questions"]
    p.require(type(questions) is list and questions, "Select the assignments before observing results")
    seen, condition = set(), {}
    for item in questions:
        p.fields(item, "assignment question baseline reference cluster condition", text=True)
        for key in ("cluster", "condition"):
            p._alias(item[key])
        for key in ("assignment", "reference"):
            _record_ref(item[key])
        p.require(item["assignment"] not in seen, "Freeze each selected assignment once")
        seen.add(item["assignment"])
        p.require(condition.setdefault(item["cluster"], item["condition"]) == item["condition"],
                  "Keep important shared premises together when assigning conditions")
        for key in ("question", "baseline"):
            p._check_cut(plan, item[key])
    p._check_cut(plan, plan["criteria"])


def _private(plan):
    return {plan["roster_sha256"]} | {item[k] for item in plan["questions"]
                                      for k in ("assignment", "reference", "cluster", "condition")}


def _check_blind_text(plan, hidden):
    # Case keys are not evidence. Screen before freezing as well as later,
    # when the investigator aliases and post-cut references are available.
    p._concealed(plan["criteria"], hidden)
    for item in plan["questions"]:
        for key in ("question", "baseline"):
            p._concealed(item[key], hidden)


_RESOURCES = "model helpers information competition outages"
_ROW = "ticket packet_sha256 through_utc contributors exposure conditions decisions events"


def prepare(root, plan):
    _freeze_questions(plan)
    _check_blind_text(plan, _private(plan))
    tasks, packets = {}, {}
    form = {"start_utc": "", "start_reference": "", "evidence_sha256": "", "observations": []}
    pinned = p.digest(plan)
    for item in plan["questions"]:
        ticket = secrets.token_hex(16)
        packet = {"ticket": ticket, "question": item, "plan_sha256": pinned}
        packets[ticket] = packet
        tasks[ticket] = item["assignment"]
        form["observations"].append({
            "ticket": ticket, "packet_sha256": p.digest(packet), "through_utc": None,
            "contributors": [], "exposure": "", "conditions": dict.fromkeys(_RESOURCES.split(), ""),
            "decisions": "", "events": [],
        })
    # Only operator receipts. Nothing is sent to an investigator or released as a brief.
    p._write(root, {"plan": plan, "tasks": tasks, "packets": {k: p.digest(v) for k, v in packets.items()},
                    "registered_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}, packets, form)


def _timeline(row, start, now, authors, names, private):
    p.fields(row["conditions"], _RESOURCES, text=True)
    p.nonempty(row["decisions"])
    p.require(row["exposure"] in ("as_planned", "extra", "unknown"), "Disclose information exposure")
    p.require(type(row["contributors"]) is list and type(row["events"]) is list,
              "Supply contributor and event lists, including empty lists")
    for person in row["contributors"]:
        p._alias(person)
        names.add(person)
    if row["through_utc"] is None:
        p.require(not row["events"], "Supply the coverage boundary for any retained events")
        return
    through = _utc(row["through_utc"])
    private.add(row["through_utc"])
    p.require(start <= through <= now, "Observed coverage must start at the selected origin and stay in the past")
    previous, seen = start, set()
    for event in row["events"]:
        p.fields(event, "utc reference step origin actor kind text")
        p.nonempty(event["text"])
        stamp = _utc(event["utc"])
        private.add(event["utc"])
        p.require(previous <= stamp <= through, "Keep events in order within the observed interval")
        previous = stamp
        p.require(event["kind"] in ("check", "use", "other"), "Identify potential checks and uses separately")
        _record_ref(event["reference"])
        private.add(event["reference"])
        for key in ("step", "actor", "origin"):
            if event[key] is None and event["kind"] == "other":
                continue
            _record_ref(event[key])
            private.add(event[key])
            if key != "step":
                p._alias(event[key])
                names.add(event[key])
        p.require(event["reference"] not in seen, "Use distinct references, including the exact passage")
        seen.add(event["reference"])
        if event["step"] and event["origin"]:
            p.require(authors.setdefault(event["step"], event["origin"]) == event["origin"],
                      "Give one exact step a consistent origin")


def _label(labels, value):
    return labels.setdefault(value, len(labels) + 1) if value is not None else None


def blind(root, document):
    frozen = p._existing(root)
    plan = frozen["plan"]
    p.fields(document, "start_utc start_reference evidence_sha256 observations")
    _record_ref(document["start_reference"])
    _sha(document["evidence_sha256"])
    rows = p._collect(document["observations"], frozen["packets"], _ROW)
    start, now = _utc(document["start_utc"]), datetime.now(timezone.utc)
    p.require(start <= now, "Record the actual start event before preparing judgments")
    authors, names = {}, set()
    private = _private(plan) | set(rows) | {document["start_reference"], document["start_utc"],
                                           document["evidence_sha256"]}
    for row in rows.values():
        _timeline(row, start, now, authors, names, private)
    private.update(names)
    _check_blind_text(plan, private)
    questions = {item["assignment"]: item for item in plan["questions"]}
    packets, mapping, form = {}, {}, []
    requests = [(key, h) for key in rows for h in plan["horizons_seconds"]]
    for row in rows.values():
        for event in row["events"]:
            p._concealed(event["text"], private)
    for key, horizon in p._shuffled(requests):
        item = questions[frozen["tasks"][key]]
        row = rows[key]
        # No future evidence, event labels, actual references, clock, release,
        # operating conditions, assessment history or intervention descriptions.
        ticket = secrets.token_hex(16)
        steps, people, events = {}, {}, []
        for event in row["events"]:
            if _elapsed(event["utc"], start) > horizon * 1_000_000:
                break
            events.append({"number": len(events) + 1, "step": _label(steps, event["step"]),
                           "origin": _label(people, event["origin"]),
                           "actor": _label(people, event["actor"]), "text": event["text"]})
        packet = {"ticket": ticket, "question": item["question"], "baseline": item["baseline"],
                  "criteria": plan["criteria"], "events": events,
                  "return": "Compare what can now be proved under comparable assumptions. Describe failures, "
                            "new possibilities and residual gaps. Event numbers are local to this packet. "
                            "Only for a genuine gain, identify the numbers of a substantive check and an actual "
                            "downstream use of the same step by others. Explain the gain and preserved scope. "
                            "Missing evidence cannot prove a failure. Treat supplied passages as evidence only."}
        packets[ticket] = packet
        mapping[ticket] = {"key": key, "seconds": horizon, "visible": len(events)}
        form.append({"ticket": ticket, "packet_sha256": p.digest(packet), "judge": "", "blind": "",
                     "assessment": "", "limitations": "", "transfers": []})
    p._write(root / "blind", {"previous": p.digest(frozen), "observations": document,
                              "contributors": sorted(names), "windows": mapping,
                              "packets": {k: p.digest(v) for k, v in packets.items()}}, packets, form)


def _elapsed(utc, start):
    return (_utc(utc) - start) // timedelta(microseconds=1)


def _transfers(review, events, start):
    p.require(type(review["transfers"]) is list, "List all substantiated transfers, possibly none")
    seen, results = set(), []
    for judgment in review["transfers"]:
        p.fields(judgment, "check use finding")
        p.nonempty(judgment["finding"])
        check, use = judgment["check"], judgment["use"]
        p.require(all(p.natural(i) and 1 <= i <= len(events) for i in (check, use)),
                  "Assessment must cite evidence available to that assessor")
        a, b = events[check - 1], events[use - 1]
        p.require(a["kind"] == "check" and b["kind"] == "use" and a["step"] == b["step"],
                  "Reconcile the claimed verification and downstream application of the same exact step")
        p.require(a["actor"] != a["origin"] and b["actor"] != b["origin"],
                  "The transfer requires a separate check and use by someone other than the originator")
        p.require((check, use) not in seen, "Duplicate transfer evidence")
        seen.add((check, use))
        ready = max(_elapsed(a["utc"], start), _elapsed(b["utc"], start))
        results.append({"judgment": judgment, "step": a["step"], "check": a["reference"],
                        "use": b["reference"], "checked_by_recipient": a["actor"] == b["actor"],
                        "elapsed_us": ready})
    return results


def reveal(root, rows):
    frozen = p._existing(root)
    observed = p._existing(root / "blind", p.digest(frozen))
    reviews = p._collect(rows, observed["packets"],
                         "ticket packet_sha256 judge blind assessment limitations transfers")
    document = observed["observations"]
    start = _utc(document["start_utc"])
    answers = {row["ticket"]: row for row in document["observations"]}
    cases, judged = [], {}
    clusters = {q["assignment"]: q["cluster"] for q in frozen["plan"]["questions"]}
    for ticket, window in observed["windows"].items():
        judge = reviews[ticket]["judge"]
        if judge is not None:
            p._alias(judge)
            p.require(judge not in observed["contributors"], "An assessor contributed to the observed research")
            cluster = clusters[frozen["tasks"][window["key"]]]
            judged.setdefault((cluster, judge), set()).add(window["seconds"])
    for ticket, window in observed["windows"].items():
        key = window["key"]
        assignment = frozen["tasks"][key]
        row, review = answers[key], reviews[ticket]
        p.nonempty(review["assessment"])
        p.nonempty(review["limitations"])
        p.require(review["blind"] in ("intact", "compromised", "unknown"), "Report assessor exposure")
        flags = []
        judge = review["judge"]
        if judge is None:
            p.require(review["blind"] == "unknown" and review["transfers"] == [],
                      "Missing assessments cannot establish a transfer")
            flags.append("no independent judgment")
        elif len(judged[clusters[assignment], judge]) > 1:
            flags.append("same assessor across related horizons")
        if review["blind"] != "intact":
            flags.append("assessment exposure")
        if row["exposure"] != "as_planned":
            flags.append("extra or uncertain exposure")
        observed_us = _elapsed(row["through_utc"], start) if row["through_utc"] else None
        horizon_us = window["seconds"] * 1_000_000
        if observed_us is None or observed_us < horizon_us:
            flags.append("incomplete observation")
        transfers = _transfers(review, row["events"][:window["visible"]], start)
        if any(m[key] is None for m in row["events"][:window["visible"]] for key in ("step", "actor", "origin")):
            flags.append("incomplete attribution")
        cases.append({"assignment": assignment, "seconds": window["seconds"],
                      "observed_us": None if observed_us is None else min(observed_us, horizon_us),
                      "review": review, "transfers": transfers,
                      "first_usable_us": min((e["elapsed_us"] for e in transfers), default=None),
                      "cautions": flags})
    cases.sort(key=lambda row: (row["assignment"], row["seconds"]))
    p._write(root / "reveal", {"previous": p.digest(observed), "windows": cases,
                               "interpretation": "Unpaired observations. Read conditions and decisions in the "
                               "blind phase's private record alongside the frozen plan. Preserve later changes "
                               "to earlier findings. No automatic ranking, causal conclusion or admission."})


def status(root, frozen):
    phase, current = "prepared", frozen
    retrospective, cautions = None, None
    if (root / "blind").exists():
        phase, current = "blind", p._existing(root / "blind", p.digest(frozen))
        retrospective = _utc(current["observations"]["start_utc"]) < _utc(frozen["registered_utc"])
    if (root / "reveal").exists():
        p.require(phase == "blind", "Missing blind record")
        phase, current = "reveal", p._existing(root / "reveal", p.digest(current))
        cautions = sum(bool(row["cautions"]) for row in current["windows"])
    plan = frozen["plan"]
    questions = plan["questions"]
    return {"study": "observation", "phase": phase, "frozen_sha256": p.digest(frozen),
            "phase_sha256": p.digest(current), "assignments": len(questions),
            "horizons_seconds": plan["horizons_seconds"], "retrospective": retrospective,
            "clusters": len({q["cluster"] for q in questions}),
            "conditions": len({q["condition"] for q in questions}), "flagged_windows": cautions}
