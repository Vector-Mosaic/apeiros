"""Matched real-filesystem receiver measurement; invoke only on RH staging.

This isolates the demonstrated growing-cursor/copy cost. It does not benchmark
SSH, Windows barriers, compression, source authentication or a real BackupSet.
The exact old module is separately admitted by the staging launcher. No
production or retained staging database is opened.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(SOURCE.parent))

from research_core import workspace_backup_transfer as candidate
from research_core import retained_rebuild_job
from research_core.json_support import canonical_json_bytes
from operational_backup.windows_io import _save_archive_cursor
from test_portable_backup_transfer import small_file_receiver_fixture

MODULE_RELATIVE = Path("systems/mathematical_research/packages/research_core/research_core/workspace_backup_transfer.py")
CUTS = ("after_publish", "after_readback", "before_commit", "after_commit")


def load_control(root: Path, expected: str):
    path = root / MODULE_RELATIVE
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise RuntimeError("baseline transfer source differs from admitted digest")
    name = "research_core._portable_receiver_measurement_control"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def output_record(receiver, payloads, module):
    state = module._small(receiver.root / "portable-cursor.json")
    if (state["index"] != len(payloads) or state["file"] is not None
            or state["copied_bytes"] != sum(map(len, payloads.values()))
            or set(state["pins"]) != set(payloads) or state["restore_test"] is not None
            or (receiver.root / "receipt.json").exists()):
        raise RuntimeError("copy fixture did not complete the exact unsealed inventory")
    output = hashlib.sha256()
    for relative, raw in payloads.items():
        path = receiver.stage / relative
        actual = module._identity(module._plain(path))
        if (actual != state["pins"][relative] or path.read_bytes() != raw
                or module.recovery._write_bit_present((actual[5],))):
            raise RuntimeError("copy fixture output or protected identity differs")
        output.update(canonical_json_bytes({"path": relative, "length": len(raw),
                                           "sha256": hashlib.sha256(raw).hexdigest()}))
    # Incarnations legitimately differ in independently materialized controls.
    # Compare the complete copy outcome, not a claimed BackupSet receipt.
    outcome = {"phase": state["phase"], "index": state["index"], "file": state["file"],
               "copied_bytes": state["copied_bytes"], "restore_test": state["restore_test"],
               "manifest": state["manifest"], "paths": list(payloads)}
    return output.hexdigest(), outcome


def progress(path, **value):
    retained_rebuild_job.atomic_snapshot(path, value)
    print(json.dumps(value, sort_keys=True), flush=True)


def measure(module, root, *, count, label, progress_path):
    preparing = time.monotonic()
    root.mkdir(mode=0o700)
    receiver, payloads = small_file_receiver_fixture(root, module=module, count=count, length=3072)
    preparation = time.monotonic() - preparing
    counts = {key: 0 for key in (
        "steps", "cursor_loads", "cursor_saves", "cursor_serialized_bytes",
        "progress_saves", "fsync_calls", "source_reads", "source_bytes",
        "payload_writes", "payload_readbacks", "observer_fsync_calls")}
    timings = {key: 0.0 for key in ("cursor_load_seconds", "cursor_save_seconds",
                                    "payload_write_seconds", "payload_readback_seconds")}
    save, small, fsync = module._save, module._small, os.fsync
    write, read = module.ResumableFileTarget._write_chunk, module._read_chunk
    canonical, snapshot_canonical = module.canonical_json_bytes, retained_rebuild_job.canonical_json_bytes
    encoding_cursor = [False]
    observing = [False]
    observer_seconds = 0.0

    def saved(path, value):
        is_cursor = path.name == "portable-cursor.json"
        counts["cursor_saves" if is_cursor else "progress_saves"] += 1
        previous, encoding_cursor[0] = encoding_cursor[0], is_cursor
        started = time.monotonic()
        try:
            return save(path, value)
        finally:
            encoding_cursor[0] = previous
            if is_cursor:
                timings["cursor_save_seconds"] += time.monotonic() - started

    def loaded(path, **kwargs):
        started = time.monotonic()
        try:
            return small(path, **kwargs)
        finally:
            if path.name == "portable-cursor.json":
                counts["cursor_loads"] += 1
                timings["cursor_load_seconds"] += time.monotonic() - started

    def encoded(original, value):
        raw = original(value)
        if encoding_cursor[0]:
            counts["cursor_serialized_bytes"] += len(raw)
        return raw

    def synced(descriptor):
        counts["observer_fsync_calls" if observing[0] else "fsync_calls"] += 1
        return fsync(descriptor)

    def written(copier, relative, cursor, raw, offset, *, final):
        counts["payload_writes"] += 1
        started = time.monotonic()
        try:
            return write(copier, relative, cursor, raw, offset, final=final)
        finally:
            timings["payload_write_seconds"] += time.monotonic() - started

    def read_back(path, *args, **kwargs):
        payload = receiver.stage in path.parents
        started = time.monotonic()
        try:
            return read(path, *args, **kwargs)
        finally:
            if payload:
                counts["payload_readbacks"] += 1
                timings["payload_readback_seconds"] += time.monotonic() - started

    def source(relative, offset, length):
        counts["source_reads"] += 1
        counts["source_bytes"] += length
        return payloads[relative][offset:offset + length]

    samples, completed, next_sample = [], 0, max(1, count // 4)
    progress(progress_path, phase=label, completed_files=0, total_files=count)
    started, previous_report = time.monotonic(), time.monotonic()
    with ExitStack() as stack:
        for owner, name, replacement in (
                (module, "_save", saved), (module, "_small", loaded), (os, "fsync", synced),
                (module.ResumableFileTarget, "_write_chunk", written), (module, "_read_chunk", read_back),
                (module, "canonical_json_bytes", lambda value: encoded(canonical, value)),
                (retained_rebuild_job, "canonical_json_bytes", lambda value: encoded(snapshot_canonical, value))):
            stack.enter_context(patch.object(owner, name, new=replacement))
        while completed < count:
            result = receiver.step(source)
            counts["steps"] += 1
            # Preserve the real outer adapter's once-per-step durable progress
            # write; Linux exercises its actual POSIX branch, not Windows I/O.
            _save_archive_cursor(root / "adapter-progress.json", result)
            counts["progress_saves"] += 1
            completed = result["copied_bytes"] // 3072
            now = time.monotonic()
            if completed >= next_sample or completed == count:
                samples.append({"completed_files": completed, "elapsed_seconds": now - started,
                                **counts, **timings})
                next_sample += max(1, count // 4)
            if now - previous_report >= 2 or completed == count:
                observing[0] = True
                observation_started = time.monotonic()
                try:
                    progress(progress_path, phase=label, completed_files=completed, total_files=count,
                             copied_bytes=result["copied_bytes"], elapsed_seconds=now - started)
                finally:
                    observer_seconds += time.monotonic() - observation_started
                    observing[0] = False
                previous_report = now
    elapsed = time.monotonic() - started
    output_sha, outcome = output_record(receiver, payloads, module)
    return {**counts, **timings, "elapsed_seconds": elapsed, "samples": samples,
            "observer_seconds": observer_seconds,
            "elapsed_includes_observer": True, "output_sha256": output_sha}, outcome, preparation


def crash_child(root, cut):
    receiver, payloads = small_file_receiver_fixture(root)
    first = next(iter(payloads))
    write, read, save = candidate.ResumableFileTarget._write_chunk, candidate._read_chunk, candidate._save

    def interrupted_write(copier, relative, cursor, raw, offset, *, final):
        result = write(copier, relative, cursor, raw, offset, final=final)
        if cut == "after_publish" and relative == first:
            os._exit(73)
        return result

    def interrupted_read(path, *args, **kwargs):
        result = read(path, *args, **kwargs)
        if cut == "after_readback" and path == receiver.stage / first:
            os._exit(73)
        return result

    def interrupted_save(path, value):
        completion = path.name == "portable-cursor.json" and value["index"] == len(payloads)
        if cut == "before_commit" and completion:
            os._exit(73)
        result = save(path, value)
        if cut == "after_commit" and completion:
            os._exit(73)
        return result

    with patch.object(candidate.ResumableFileTarget, "_write_chunk", new=interrupted_write), patch.object(
            candidate, "_read_chunk", new=interrupted_read), patch.object(candidate, "_save", new=interrupted_save):
        receiver.step(lambda path, offset, length: payloads[path][offset:offset + length])
    raise RuntimeError("crash cut was not reached")


def compatibility_and_crash_probes(root, control):
    for cut in CUTS:
        case = root / cut
        case.mkdir(mode=0o700)
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                                 "--probe-cut", cut, "--work-root", str(case)], check=False)
        if result.returncode != 73:
            raise RuntimeError(f"process interruption did not reach {cut}")
        receiver, payloads = small_file_receiver_fixture(case)
        first = receiver.stage / next(iter(payloads))
        before = candidate._identity(candidate._plain(first))
        durable = candidate._small(receiver.root / "portable-cursor.json")
        if cut == "after_commit":
            if durable["index"] != len(payloads):
                raise RuntimeError("successful cursor save was not durable")
        else:
            if (durable["index"], durable["copied_bytes"]) != (0, 0):
                raise RuntimeError("interrupted batch advanced its durable cursor")
            receiver.step(lambda path, offset, length: payloads[path][offset:offset + length])
        output_record(receiver, payloads, candidate)
        if candidate._identity(candidate._plain(first)) != before:
            raise RuntimeError("batch replay replaced its published inode")

    case = root / "legacy-reader"
    case.mkdir(mode=0o700)
    receiver, payloads = small_file_receiver_fixture(case)
    try:
        receiver.step(lambda *_: (_ for _ in ()).throw(InterruptedError("after durable intent")))
    except InterruptedError:
        pass
    before = (receiver.root / "portable-cursor.json").read_bytes()
    old_receiver, _ = small_file_receiver_fixture(case, module=control)
    def forbidden(*_args, **_kwargs):
        raise AssertionError("old reader touched a new batch payload")
    with patch.object(control.ResumableFileTarget, "_write_chunk", new=forbidden):
        try:
            old_receiver.step(forbidden)
        except KeyError as exc:
            if exc.args != ("offset",):
                raise
        else:
            raise RuntimeError("old reader accepted a new active batch")
    if (receiver.root / "portable-cursor.json").read_bytes() != before:
        raise RuntimeError("old reader changed a new batch cursor")
    receiver, payloads = small_file_receiver_fixture(case)
    receiver.step(lambda path, offset, length: payloads[path][offset:offset + length])
    output_record(receiver, payloads, candidate)
    return {"fresh_process_crash_cuts": list(CUTS), "legacy_reader_fails_closed": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("pilot", "scale"))
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--result", type=Path)
    parser.add_argument("--baseline-source", type=Path)
    parser.add_argument("--baseline-transfer-sha256")
    parser.add_argument("--probe-cut", choices=CUTS, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.probe_cut:
        crash_child(args.work_root, args.probe_cut)
        return
    if not all((args.mode, args.result, args.baseline_source, args.baseline_transfer_sha256)):
        parser.error("measurement requires mode, result and exact baseline source bindings")
    root = args.work_root
    if (not root.is_absolute() or root != root.resolve() or root.exists()
            or not root.parent.is_dir() or args.result.exists()):
        raise RuntimeError("measurement needs a new canonical child and a new result path")
    control = load_control(args.baseline_source, args.baseline_transfer_sha256)
    root.mkdir(mode=0o700)
    count = 512 if args.mode == "pilot" else 11350
    result = {"schema": "rh.portable_receiver_batch_measurement.v1", "mode": args.mode,
              "files": count, "payload_bytes": count * 3072, "copy_only": True,
              "baseline_source_sha256": args.baseline_transfer_sha256,
              "candidate_source_sha256": hashlib.sha256(Path(candidate.__file__).read_bytes()).hexdigest(),
              "status": "running"}
    try:
        result["control"], old_outcome, old_preparation = measure(
            control, root / "control", count=count, label="control", progress_path=root / "progress.json")
        result["candidate"], new_outcome, new_preparation = measure(
            candidate, root / "candidate", count=count, label="candidate", progress_path=root / "progress.json")
        result["output_equal"] = result["control"]["output_sha256"] == result["candidate"]["output_sha256"]
        result["copy_outcome_equal"] = old_outcome == new_outcome
        if not result["output_equal"] or not result["copy_outcome_equal"]:
            raise RuntimeError("matched receiver outputs differ")
        result["preparation_seconds"] = old_preparation + new_preparation
        if args.mode == "pilot":
            result["compatibility"] = compatibility_and_crash_probes(root, control)
        cleanup_started = time.monotonic()
        # These exact new disposable children were created above. Retain the
        # result/progress, never touch either admitted source or a database.
        for name in ("control", "candidate", *CUTS, "legacy-reader"):
            path = root / name
            if path.exists():
                shutil.rmtree(path)
        result["cleanup_seconds"] = time.monotonic() - cleanup_started
        result["status"] = "complete"
    except BaseException as exc:
        result["status"], result["failure_type"] = "failed", type(exc).__name__
        retained_rebuild_job.atomic_snapshot(args.result, result)
        raise
    retained_rebuild_job.atomic_snapshot(args.result, result)
    print(json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
