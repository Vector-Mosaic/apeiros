#!/usr/bin/env python3
"""Prepare, inspect or search the independent offline scientific Mission foundation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "systems/mathematical_research/packages/research_core"))

from research_core.mission_preparation import CHARTER_MISSIONS, PROJECT_ID, inspect_preparation, prepare_mission
from research_core.json_support import loads_strict_json_object
from research_core.mission_interface import MissionInterfaceError
from research_core.workspace_store import WorkspaceStoreError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "inspect", "read"))
    parser.add_argument("--workspace-root", required=True, type=Path,
                        help="absolute location for the independent inactive Store")
    parser.add_argument("--project-id", choices=tuple(CHARTER_MISSIONS), default=PROJECT_ID,
                        help="scientific project to bind (defaults to BSD)")
    parser.add_argument("--source-commit", required=True,
                        help="full Git commit containing this checkout's exact project target")
    parser.add_argument("--canonical-root", type=Path, default=REPO_ROOT,
                        help="checkout holding the committed scientific input (defaults to the current release)")
    parser.add_argument("--selection", help="for read: standard discover, source_read or discovery_status JSON")
    parser.add_argument("--collection", choices=("project", "shared-library", "mission-archive"),
                        help="for read: project index (default) or the external-only shared library")
    parser.add_argument("--continuation", help="for read: the previous result's continuation JSON and identical selection")
    args = parser.parse_args()
    if args.operation == "read" and args.selection is None:
        parser.error("read requires --selection")
    if args.operation != "read" and any(v is not None for v in (args.selection, args.collection, args.continuation)):
        parser.error("--selection, --collection and --continuation apply only to read")
    try:
        if args.operation == "read":
            from research_core.prepared_discovery import PreparedDiscoveryReader
            reader = PreparedDiscoveryReader(args.workspace_root, args.project_id, CHARTER_MISSIONS[args.project_id],
                canonical_root=args.canonical_root, expected_commit=args.source_commit)
            result = reader.read(loads_strict_json_object(args.selection), collection=args.collection,
                                 continuation=loads_strict_json_object(args.continuation) if args.continuation else None)
        else:
            operation = prepare_mission if args.operation == "prepare" else inspect_preparation
            result = operation(args.workspace_root, repo_root=args.canonical_root, source_commit=args.source_commit,
                               project_id=args.project_id)
    except (TypeError, ValueError, OSError, WorkspaceStoreError, MissionInterfaceError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
