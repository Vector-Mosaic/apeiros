"""Operate an in-place native index transition on an enrolled original Mission Store."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time

from . import schema13_index_placement as placement
from . import schema13_index_snapshot as snapshot
from . import schema13_index_transition as transition
from . import workspace_store as store
from .json_support import canonical_json_bytes, loads_strict_json_object
from .release_native_runtime import _read_binding, release_native_environment
from .retained_rebuild_contract import RebuildContractError
from .retained_rebuild_job import StopControl, StopRequested


def _object(path):
    path = snapshot._absolute(path)
    if snapshot._plain(path).st_size > 64 * 1024:
        raise RebuildContractError("operator control exceeds its bounded envelope")
    return loads_strict_json_object(path.read_bytes())


def _record(operation, value):
    record = json.dumps({"time_unix": time.time(), **value}, separators=(",", ":"))
    path = operation / "progress.jsonl"
    if path.exists():
        snapshot._plain(path)
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "a", encoding="utf-8") as stream:
        stream.write(record + "\n")
    print(record, file=sys.stderr, flush=True)


def execute(args, stop):
    root, operation = snapshot._absolute(args.workspace), snapshot._absolute(args.operation)
    custody = snapshot._plain(operation, directory=True)
    if os.name == "posix" and (custody.st_uid != os.geteuid() or custody.st_mode & 0o077):
        raise RebuildContractError("the operation requires its own private service-account directory")
    source_paths = store.WorkspacePaths.from_root(root)
    if operation == source_paths.root or operation in source_paths.root.parents or source_paths.root in operation.parents:
        raise RebuildContractError("operator directory and original Store cannot overlap")
    binding = dict(workspace_root=root, project_id=args.project, mission_id=args.mission)
    snapshot_dir = snapshot._absolute(args.source or operation / "source")
    request_path = operation / "request.json"
    shadow = operation / "shadow.sqlite3"
    last_event = -float("inf")

    def progress(event):
        nonlocal last_event
        stop.check()
        now = time.monotonic()
        if now - last_event >= 1 or event.get("phase") in {"committing", "committed", "retired_original_index"}:
            _record(operation, event)
            last_event = now

    installed = _read_binding(args.release)
    if installed is None:
        raise RebuildContractError("operation requires the selected sealed native runtime")
    native_sha = installed[0][1]
    if args.action == "snapshot":
        return snapshot.prepare_snapshot(root, args.project, args.mission, args.output or snapshot_dir, progress=progress)
    if args.action == "request":
        metadata = snapshot._manifest(snapshot_dir)
        if any(metadata[k] != str(v) for k, v in binding.items()):
            raise RebuildContractError("captured input does not belong to the original Store and Mission")
        return snapshot.prepare_request(snapshot_dir, request_path, release_sha=args.release.name,
                                        native_sha256=native_sha, job_id=args.job_id)
    request = snapshot.read_request(request_path)
    if (request["software"]["native_sha256"] != native_sha or request["software"]["release_sha"] != args.release.name
            or request["source"]["project_id"] != args.project or request["source"]["backup_root"] != str(snapshot_dir)):
        raise RebuildContractError("operation, original, release and native runtime must match the issued request")
    enrollment = snapshot.validate_enrollment(snapshot_dir, **binding, manifest_sha256=request["source"]["manifest_sha256"])
    if args.action == "status":
        return transition.status(shadow, request)
    if args.action == "replay":
        through = snapshot._absolute(args.through or snapshot_dir)
        if through != snapshot_dir:
            snapshot._validate_fixed_bytes(snapshot_dir, enrollment, progress)
        captured = snapshot.validate_snapshot(through, **binding, progress=progress)
        if captured["project_commit"] < enrollment["project_commit"]:
            raise RebuildContractError("replay input precedes the enrolled capture")
        result = transition.catch_up(shadow, request=request, source_database=through / "workspace.sqlite3",
                                     limits=_object(args.limits), progress=progress)
        _record(operation, {"phase": "replay_complete", "completed_cut": result["source_cut"]})
        return result
    if args.action == "size":
        return placement.inspect_transfer(shadow, progress=progress)
    return placement.install(root, project_id=args.project, mission_id=args.mission, request=request,
                             shadow_database=shadow, expected_database_identity=enrollment["original_database_identity"],
                             command_id="schema13-native:" + request["job_id"], created_at=store._utc_now(), progress=progress)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path, help="original Mission Store")
    parser.add_argument("--project", required=True)
    parser.add_argument("--mission", required=True)
    parser.add_argument("--operation", required=True, type=Path, help="separate existing operator-owned private directory")
    parser.add_argument("--release", required=True, type=Path, help="immutable installed release root")
    parser.add_argument("--source", type=Path, help="previously captured protected base snapshot directory")
    actions = parser.add_subparsers(dest="action", required=True)
    capture = actions.add_parser("snapshot", help="capture a fixed original cut while research runs")
    capture.add_argument("--output", type=Path, help="a new protected directory for a later snapshot")
    request = actions.add_parser("request", help="bind this input to the release and native runtime")
    request.add_argument("--job-id", required=True, help="32 lower-case hexadecimal digits")
    advance = actions.add_parser("replay", help="start or resume native construction from original scientific journals")
    advance.add_argument("--through", type=Path, help="a later fixed original snapshot")
    advance.add_argument("--limits", required=True, type=Path, help="qualified per-cut source work envelope")
    actions.add_parser("status", help="read the last durable native checkpoint")
    actions.add_parser("size", help="size the five permanent tables before pausing research")
    actions.add_parser("place", help="install in the quiescent original file, or reconcile a committed placement")
    args = parser.parse_args(argv)
    stop = StopControl()
    try:
        with release_native_environment(args.release), stop.installed():
            result = execute(args, stop)
    except StopRequested:
        _record(args.operation, {"status": "stopped", "action": args.action})
        return 130
    print(canonical_json_bytes(result).decode(), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
