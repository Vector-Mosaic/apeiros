"""Offline comparison on operator-supplied data. Uses the Python standard library."""

import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import observation
import protocol

ENTRY = "python3 -IB systems/mathematical_research/checks/research_comparison/compare.py"
TOOL = "apeiros.compare"
PURPOSE = "Compare matched work or review changes in individual assignments over time."
OPTIONS = {
    "run": "Private directory. Choose a new path on prepare, then reuse it for all other steps.",
    "plan": "JSON plan with paired cases, or an observation plan.",
    "answers": "A completed copy of form.json, including missing responses.",
    "reviews": "A completed copy of blind/form.json with independent judgments.",
}

VERBS = {
    "usage": ("Explain offline comparison without reading a run.", "none", ()),
    "prepare": ("Freeze matched openings or select observations before outcomes.",
                "Create run/ with private record, packets/ and form.json. Observation packets are operator-only.",
                ("run", "plan")),
    "blind": ("Bind all responses or timelines to frozen questions and hide condition and author.",
              "Create run/blind/ with private record, assessor packets/ and form.json.", ("run", "answers")),
    "reveal": ("Bind independent judgments before disclosing assignments and later evidence together.",
               "Create run/reveal/record.json with comparison, resource observations and cautions.", ("run", "reviews")),
    "status": ("Check published record chain and packet integrity without printing contents.", "none", ("run",)),
}


def parser():
    root = argparse.ArgumentParser(prog=ENTRY, description=PURPOSE)
    subs = root.add_subparsers(dest="command", required=True)
    for name, (summary, effect, options) in VERBS.items():
        sub = subs.add_parser(name, help=summary, description=f"{summary} Effects — {effect}", allow_abbrev=False)
        for key in options:
            sub.add_argument(f"--{key}", required=True, type=Path, help=OPTIONS[key])
        sub.add_argument("--format", choices=("text", "json"), default="text", help="Result representation")
    return root


def tool_result_payload(*, tool_id, verb, summary, data, warnings):
    return dict(tool_id=tool_id, verb=verb, status="ok", summary=summary, data=data, warnings=warnings)


def run(args):
    if args.command == "prepare":
        plan = protocol.read(args.plan)
        protocol.require(type(plan) is dict, "Supply a JSON object for the study plan")
        if "study" in plan:
            observation.prepare(args.run, plan)
        else:
            protocol.prepare(args.run, plan)
    frozen = protocol._existing(args.run)
    study = observation if "study" in frozen["plan"] else protocol
    if args.command == "blind":
        study.blind(args.run, protocol.read(args.answers))
    elif args.command == "reveal":
        study.reveal(args.run, protocol.read(args.reviews))
    if study is observation:
        data = observation.status(args.run, frozen)
        warnings = ["Unpaired observations. No automatic verdict on improvement or its cause."]
        if data["retrospective"]:
            warnings.append("The observed period began before registration. Treat it as a reconstruction.")
        if data["flagged_windows"]:
            warnings.append("Inspect missing work, follow-up coverage and information exposures.")
        summary = (f"{data['phase']} with {data['assignments']} assignments in {data['clusters']} clusters, "
                   f"{data['conditions']} conditions and horizons of {data['horizons_seconds']} seconds. "
                   f"Flagged windows {data['flagged_windows'] if data['flagged_windows'] is not None else 'pending'}.\n"
                   f"Frozen {data['frozen_sha256']}\nPhase {data['phase_sha256']}")
        return tool_result_payload(tool_id=TOOL, verb=args.command, summary=summary, data=data, warnings=warnings)
    data = protocol.status(args.run)
    warnings = []
    absent = [label for label, count in data["coverage"].items() if count == 0]
    if absent:
        warnings.append("No cases for " + ", ".join(absent) + ". Restrict conclusions to the selected cases.")
    if data["flagged"]:
        warnings.append("Inspect exposure, resource and missing-work disclosures before interpreting contrasts.")
    summary = (f"{data['phase']} with {data['pairs']} pairs, coverage {data['coverage']}, "
               f"flagged pairs {data['flagged'] if data['flagged'] is not None else 'pending'}.\n"
               f"Frozen {data['frozen_sha256']}\nPhase {data['phase_sha256']}")
    return tool_result_payload(tool_id=TOOL, verb=args.command, summary=summary, data=data, warnings=warnings)


def main():
    root = parser()
    args = root.parse_args(sys.argv[1:] or ["usage"])
    if args.command == "usage":
        if args.format == "text":
            root.print_help()
        else:
            print(json.dumps({"status": "ok", "verbs": VERBS, "options": OPTIONS}))
        return 0
    try:
        result = run(args)
    except (ValueError, TypeError, KeyError, OSError, RecursionError) as error:
        reason = str(error) if isinstance(error, protocol.Invalid) else "Unreadable input or inconsistent record"
        result = dict(status="error", summary=reason, warnings=[])
    if args.format == "json":
        print(json.dumps(result))
    else:
        print(result["summary"])
        for warning in result["warnings"]:
            print(warning)
    return 0 if result["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
