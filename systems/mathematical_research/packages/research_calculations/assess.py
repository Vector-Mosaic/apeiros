"""Turn an optional pilot and a research decision into a searchable Evidence draft."""

from __future__ import annotations

from datetime import datetime, timezone
from fractions import Fraction
import math
import re

FIELDS = ("question", "settles", "disposition", "obstacle", "unsettled", "revisit")
PHASE = ("name", "unit", "total", "done", "pilotUnits", "pilotSeconds")
EXAMPLE = {
    "question": "Is the derivative positive?", "settles": "A strictly positive rigorous lower bound",
    "disposition": "reduced", "obstacle": "storage", "unsettled": "Signs after this pilot",
    "revisit": "A checked block stream that fits the available volume",
    "phases": [dict(zip(PHASE, ("traces", "primes", 1000000, 0, 10000, 2.0)))],
    "peakAdditionalBytes": 2000000000,
    "recovery": "One uncommitted block per active lane. Resume from verified blocks.",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def natural(x, name):
    require(type(x) is int and 0 <= x < 2**53, f"expected a nonnegative safe integer for {name}")
    return x


def planned_integer(value, name):
    """Keep large forecasts lossless across clients that read JSON numbers as doubles."""
    if type(value) is str and re.fullmatch(r"0|[1-9][0-9]*", value):
        return int(value)
    return natural(value, name)


def duration(value):
    try:
        return float(value)
    except OverflowError:
        return None


def storage(snapshot, peak):
    # Observations from calculation usage are informational only and confer no resource rights.
    physical = snapshot.get("physical", {})
    require(type(physical) is dict, "invalid physical storage snapshot")
    local = snapshot.get("workspaceAvailableBytes")
    if local is not None:
        local = natural(local, "workspaceAvailableBytes")
    available = None
    if (physical.get("state") == "observed" and isinstance(snapshot.get("selectedVolume"), str)
            and snapshot["selectedVolume"] and physical.get("volume") == snapshot["selectedVolume"]):
        sampled = datetime.fromisoformat(physical["sampledAt"])
        if sampled.tzinfo and 0 <= (datetime.now(timezone.utc) - sampled).total_seconds() <= 120:
            available = natural(physical["physicalAvailableBytes"], "physicalAvailableBytes")
    known = [value for value in (available, local) if value is not None]
    check = "unknown"
    if peak is not None and known:
        if planned_integer(peak, "peakAdditionalBytes") > min(known):
            check = "exceeds_observed_space"
        elif len(known) == 2:
            check = "within_both_observations"
    return dict(workspaceAvailableBytes=local, physicalAvailableBytes=available,
                sampledAt=physical.get("sampledAt") if available is not None else None,
                peakAdditionalBytes=peak, comparison=check)


def assess(data):
    optional = {"phases", "peakAdditionalBytes", "storage", "recovery"}
    require(type(data) is dict and set(FIELDS) <= set(data) <= set(FIELDS) | optional,
            "use the fields listed under assess in usage")
    for field in (*FIELDS, "recovery"):
        if field in data:
            require(type(data[field]) is str and data[field].strip(), f"supply {field}")
    disposition, obstacle = data["disposition"], data["obstacle"]
    require(disposition in ("planned", "reduced", "deferred", "declined", "completed"),
            "unknown disposition")
    require(re.fullmatch(r"[a-z][a-z0-9_-]*", obstacle), "use a short searchable obstacle term")
    measurements = data.get("phases", [])
    require(type(measurements) is list, "phases must be a list")
    projected = []
    total_time = Fraction(0)
    for item in measurements:
        require(type(item) is dict and set(PHASE) == set(item), "provide a complete measured phase")
        for field in ("name", "unit"):
            require(type(item[field]) is str and item[field].strip(), f"supply phase {field}")
        total = planned_integer(item["total"], "total")
        done = planned_integer(item["done"], "done")
        units = natural(item["pilotUnits"], "pilotUnits")
        seconds = item["pilotSeconds"]
        require(done <= total and total and units and
                type(seconds) in (int, float) and 0 < seconds < 2**53, "invalid scope or pilot")
        rate = units / seconds
        require(math.isfinite(rate), "invalid measured rate")
        phase_time = (total - done) * Fraction(seconds) / units
        total_time += phase_time
        projected.append(dict(item, ratePerSecond=rate, remainingSecondsAtPilotRate=duration(phase_time)))
    peak = data.get("peakAdditionalBytes")
    if "peakAdditionalBytes" in data:
        planned_integer(peak, "peakAdditionalBytes")
    snapshot = data.get("storage", {})
    require(type(snapshot) is dict, "supply storage from calculation usage or omit it")
    remaining = duration(total_time) if projected else None
    lines = [f"Calculation {disposition} [calculation-{obstacle}]", data["question"],
             f'The decision requires {data["settles"]}.']
    for row in projected:
        seconds = row["remainingSecondsAtPilotRate"]
        estimate = (f"{seconds:.5g} seconds remain in this phase." if seconds is not None
                    else "the remaining time exceeds the numeric range.")
        lines.append(f"{row['name']} has {row['done']}/{row['total']} {row['unit']} complete. "
                     f"At {row['ratePerSecond']:.5g} per second, {estimate}")
    if projected and remaining is None:
        lines.append("The sequential estimate exceeds the numeric range.")
    if peak is not None:
        lines.append(f"Estimated additional peak storage is {peak} bytes.")
    if "recovery" in data:
        lines.append(data["recovery"])
    lines.extend([f'What remains open is {data["unsettled"]}.', f'Revisit when {data["revisit"]}.'])
    return dict(schemaVersion="mathematical_research.calculation_assessment.v1",
                decision={key: data[key] for key in FIELDS}, phases=projected,
                sequentialMeasuredPhasesSeconds=remaining,
                assumption="Measured phases run sequentially at their pilot rates. Other costs are unknown.",
                recovery=data.get("recovery"), storage=storage(snapshot, peak),
                evidenceDraft="\n".join(lines))
