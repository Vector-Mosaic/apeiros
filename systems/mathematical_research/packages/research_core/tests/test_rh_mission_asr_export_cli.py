"""Focused ASR export CLI wiring; execute on RH staging, not the live Store.

The signal/resume cases use disposable legacy-schema checkpoints and the
explicitly qualified staging native library for incremental SHA-256. One case
retains >128 MiB of valid SQLite freelist pages to exercise actual 64 MiB units.
Neither claims a native-format database fixture. Existing borrowed-source and
portable-transfer tests own receiver/finalizer and native-format coverage.
"""
from __future__ import annotations

from contextlib import ExitStack, closing
import hashlib
import importlib.util
import os
from pathlib import Path
import signal
import select
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_core import native_store
from research_core import workspace_backup_transfer as transfer
from research_core import workspace_recovery as recovery
from research_core import workspace_store as store_module
from research_core.json_support import canonical_json_bytes, loads_strict_json_object


REPO_ROOT = Path(__file__).resolve().parents[5]
SPEC = importlib.util.spec_from_file_location(
    "rh_mission_asr_export_wiring_tool", REPO_ROOT / "scripts/tools/rh_mission.py")
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)
OPTIONS = {"workspace_root": None, "project_id": None, "mission_id": None}


def _request(generation: str) -> dict:
    return {"schema_version": "mathematical_research.asr0a_export_owner_request.v1",
            "mission_id": TOOL.DOT6_MISSION_ID, "generation_id": generation}


def _full_chunk_child(config_path: str, mode: str, event_fd: int, gate_fd: int) -> int:
    """Fixture subprocess: real CLI with only temporary Store/release selection.

    The observer never changes a production chunk or cursor. Its test barrier
    follows one durable real step, letting the parent deliver a genuine signal
    deterministically; this is boundary coverage, not mid-native preemption.
    """
    from research_core.workspace_paths import WorkspacePaths

    config = loads_strict_json_object(Path(config_path).read_bytes())
    root = Path(config["root"])
    store = store_module.WorkspaceStore.open(WorkspacePaths.from_root(root / "workspace"),
        expected_project_id=TOOL.DOT6_PROJECT_ID)
    trace = {"pid": os.getpid(), "start_ticks": int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19]),
             "budgets": [], "hash_bytes": [], "native_sha256": None, "signal_received": False}
    started = time.monotonic()
    original_preparation, original_hash = transfer.ClaimedCheckpointPreparation, transfer.sha256_step

    def counted_hash(connection, state, chunk, final):
        trace["hash_bytes"].append(len(chunk))
        return original_hash(connection, state, chunk, final)

    class ObservedPreparation(original_preparation):
        def __init__(self, **kwargs):
            trace["native_sha256"] = kwargs["hash_connection"]._native_store_bridge.library_sha256
            super().__init__(**kwargs)

        def step(self, *, byte_budget):
            trace["budgets"].append(byte_budget)
            progress = super().step(byte_budget=byte_budget)
            if mode == "stop" and len(trace["budgets"]) == 1:
                assert byte_budget == transfer.MAX_CHUNK
                assert progress["phase"] == "source_hash"
                assert progress["completed_bytes"] == transfer.MAX_CHUNK
                handler = signal.getsignal(signal.SIGTERM)
                assert callable(handler)

                def observed_stop(signum, frame):
                    handler(signum, frame)  # The actual CLI stop flag.
                    trace["signal_received"] = True
                    os.write(event_fd, b"T")

                signal.signal(signal.SIGTERM, observed_stop)
                os.write(event_fd, b"R")
                if os.read(gate_fd, 1) != b"G":
                    raise RuntimeError("fixture boundary was not released")
            return progress

    try:
        with (patch.object(TOOL, "_asr0a_store", return_value=store),
              patch.object(TOOL, "MISSION_STATE_ROOT", root),
              patch.object(TOOL, "REPO_ROOT", Path(config["release"])),
              patch.object(TOOL, "_read_owner_release_commit", return_value=config["release_sha"]),
              patch.object(transfer, "ClaimedCheckpointPreparation", ObservedPreparation),
              patch.object(transfer, "sha256_step", side_effect=counted_hash),
              patch.object(store_module.WorkspaceStore, "_checkpoint_source_digest",
                side_effect=AssertionError("CLI repeated the whole claimed-source hash"))):
            return TOOL.main(["owner-prepare-asr0a-export", "--request", str(root / "request.json"),
                              "--format", "json"])
    finally:
        trace["elapsed_seconds"] = time.monotonic() - started
        (root / (mode + "-trace.json")).write_bytes(canonical_json_bytes(trace))


@unittest.skipUnless(os.name == "posix", "ASR source and signals are qualified on Linux staging")
class ASRExportCLITests(unittest.TestCase):
    def test_full_chunk_subprocess_sigterm_and_same_generation_resume(self):
        from test_workspace_recovery import WorkspaceRecoveryTests

        fixture_started = time.monotonic()
        self.assertTrue(os.environ.get("RH_NATIVE_INDEX_LIBRARY"), "qualified staging native library required")
        self.assertTrue(os.environ.get("RH_NATIVE_INDEX_SHA256"), "qualified staging native SHA required")
        fixture = WorkspaceRecoveryTests("runTest")
        fixture.fixture_project_id, fixture.fixture_mission_id = TOOL.DOT6_PROJECT_ID, TOOL.DOT6_MISSION_ID
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        before = fixture.store.read_metadata()
        # Only this disposable legacy fixture grows. A dropped scratch table
        # leaves valid SQLite freelist pages, not a scientific record or a
        # fabricated trailing-byte source. Never VACUUM the resulting fixture.
        with closing(sqlite3.connect(fixture.paths.database, isolation_level=None)) as database:
            self.assertEqual(database.execute("PRAGMA auto_vacuum").fetchone()[0], 0)
            database.execute("PRAGMA secure_delete = OFF")
            database.execute("CREATE TABLE asr_full_chunk_fixture_padding (body BLOB)")
            database.execute("INSERT INTO asr_full_chunk_fixture_padding VALUES (zeroblob(?))",
                             (2 * transfer.MAX_CHUNK + 4096,))
            database.execute("DROP TABLE asr_full_chunk_fixture_padding")
            self.assertIsNone(database.execute("SELECT name FROM sqlite_master WHERE name = ?",
                                               ("asr_full_chunk_fixture_padding",)).fetchone())
            self.assertEqual(database.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone(), (0, 0, 0))
        self.assertEqual(fixture.store.read_metadata(), before)
        writer, checkpoint = fixture.complete_checkpoint_and_keep_writer()
        handoff = fixture.publish_checkpoint_source(writer, checkpoint)
        fixture.release_writer(handoff.successor_lease)
        source = handoff.source
        self.assertIsNotNone(source)
        self.assertGreater(source.byte_length, 2 * transfer.MAX_CHUNK)
        self.assertLess(source.byte_length, 3 * transfer.MAX_CHUNK)
        generation = fixture.checkpoint_source_claim_id(source).removeprefix("asr0a.")
        request = _request(generation)
        request_raw = canonical_json_bytes(request)
        (fixture.root / "request.json").write_bytes(request_raw)
        operation = fixture.root / "backup-transfer" / TOOL.DOT6_MISSION_ID
        operation.mkdir(parents=True, mode=0o700)
        release, release_sha = fixture.installed_release_fixture()
        config = fixture.root / "child-config.json"
        config.write_bytes(canonical_json_bytes({"root": str(fixture.root), "release": str(release),
                                                "release_sha": release_sha}))
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join(str(item) for item in (
            REPO_ROOT / "systems/mathematical_research/packages/research_core",
            REPO_ROOT / "systems/workstation_control/packages", REPO_ROOT, environment.get("PYTHONPATH", "")))
        event_read, event_write = os.pipe()
        gate_read, gate_write = os.pipe()
        command = [sys.executable, str(Path(__file__).resolve()), "--full-chunk-child", str(config)]
        process = None

        def receive_event(expected):
            log = fixture.root / "stop-cli.log"
            self.assertTrue(select.select([event_read], [], [], 60)[0],
                            "fixture child did not reach boundary: " + log.read_text())
            self.assertEqual(os.read(event_read, 1), expected, log.read_text())

        source_setup_seconds = time.monotonic() - fixture_started
        try:
            with (fixture.root / "stop-cli.log").open("wb") as output:
                process = subprocess.Popen([*command, "stop", str(event_write), str(gate_read)],
                    stdout=output, stderr=subprocess.STDOUT, env=environment, pass_fds=(event_write, gate_read))
                os.close(event_write)
                event_write = -1
                os.close(gate_read)
                gate_read = -1
                receive_event(b"R")
                start_ticks = int(Path(f"/proc/{process.pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
                prepared_raw = (operation / "prepared.json").read_bytes()
                prepared = loads_strict_json_object(prepared_raw)
                cursor = loads_strict_json_object((operation / "hash-cursor.json").read_bytes())
                progress = loads_strict_json_object((operation / "progress.json").read_bytes())
                self.assertEqual(cursor["offset"], transfer.MAX_CHUNK)
                self.assertIsNone(cursor["digest"])
                self.assertEqual(progress["completed_bytes"], transfer.MAX_CHUNK)
                self.assertEqual(progress["total_bytes"], source.byte_length)
                self.assertEqual(progress["maximum_repeated_bytes"], transfer.MAX_CHUNK)
                self.assertIsNone(progress["source_export_sha256"])
                self.assertFalse((operation / "export.json").exists())
                signal_started = time.monotonic()
                process.send_signal(signal.SIGTERM)
                receive_event(b"T")
                os.write(gate_write, b"G")
                self.assertEqual(process.wait(timeout=20), 1, (fixture.root / "stop-cli.log").read_text())
                signal_stop_seconds = time.monotonic() - signal_started
            stopped = loads_strict_json_object((fixture.root / "stop-cli.log").read_bytes())
            self.assertEqual(stopped["errors"][0]["code"], "checkpoint_source_preparation_stopped")
            first = loads_strict_json_object((fixture.root / "stop-trace.json").read_bytes())
            self.assertEqual((first["pid"], first["start_ticks"]), (process.pid, start_ticks))
            self.assertTrue(first["signal_received"])
            self.assertEqual(first["budgets"], [transfer.MAX_CHUNK])
            self.assertEqual(first["hash_bytes"], [transfer.MAX_CHUNK])
            self.assertEqual(loads_strict_json_object((operation / "hash-cursor.json").read_bytes()), cursor)
            self.assertFalse(Path(f"/proc/{process.pid}").exists())
        finally:
            for descriptor in (event_read, event_write, gate_read, gate_write):
                if descriptor >= 0:
                    os.close(descriptor)
            if process is not None and process.poll() is None:
                # Failure cleanup targets only this exact disposable child.
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)

        with (fixture.root / "resume-cli.log").open("wb") as output:
            resumed = subprocess.run([*command, "resume", "-1", "-1"], stdout=output,
                stderr=subprocess.STDOUT, env=environment, timeout=90, check=False)
        self.assertEqual(resumed.returncode, 0, (fixture.root / "resume-cli.log").read_text())
        second = loads_strict_json_object((fixture.root / "resume-trace.json").read_bytes())
        offer = loads_strict_json_object((fixture.root / "resume-cli.log").read_bytes())["data"]
        export_raw = (operation / "export.json").read_bytes()
        export = loads_strict_json_object(export_raw)
        self.assertEqual((operation / "prepared.json").read_bytes(), prepared_raw)
        self.assertEqual((fixture.root / "request.json").read_bytes(), request_raw)
        self.assertEqual(prepared["admission"]["metadata"]["claim_id"], "asr0a." + generation)
        self.assertEqual(export["claim_id"], "asr0a." + generation)
        self.assertEqual(export["checkpoint_source"], source.source_binding_payload())
        self.assertEqual(export["files"][0]["identity"], prepared["admission"]["file_identity"])
        self.assertEqual(offer["export_sha256"], hashlib.sha256(export_raw).hexdigest())
        self.assertEqual(second["budgets"], [transfer.MAX_CHUNK, transfer.MAX_CHUNK])
        self.assertEqual(sum(first["hash_bytes"]) + sum(second["hash_bytes"]), source.byte_length)
        self.assertEqual(first["native_sha256"], os.environ["RH_NATIVE_INDEX_SHA256"])
        self.assertEqual(second["native_sha256"], first["native_sha256"])
        print(canonical_json_bytes({"fixture": "asr_cli_full_chunk_sigterm_resume",
            "source_bytes": source.byte_length, "chunk_bytes": transfer.MAX_CHUNK,
            "stopped_after_bytes": cursor["offset"], "total_hashed_bytes": source.byte_length,
            "source_setup_seconds": source_setup_seconds, "signal_stop_seconds": signal_stop_seconds,
            "stop_seconds": first["elapsed_seconds"], "resume_seconds": second["elapsed_seconds"],
            "fixture_total_seconds": time.monotonic() - fixture_started,
            "same_claim_and_source": True}).decode())

    def test_prepare_signals_preserve_claim_cursor_and_same_generation_resume(self):
        from test_workspace_recovery import WorkspaceRecoveryTests

        # Fail an unbound test invocation rather than silently replacing the
        # loaded-native proof with a mock or reporting a skipped qualification.
        self.assertTrue(os.environ.get("RH_NATIVE_INDEX_LIBRARY"), "qualified staging native library required")
        self.assertTrue(os.environ.get("RH_NATIVE_INDEX_SHA256"), "qualified staging native SHA required")
        fixture = WorkspaceRecoveryTests("runTest")
        fixture.fixture_project_id = TOOL.DOT6_PROJECT_ID
        fixture.fixture_mission_id = TOOL.DOT6_MISSION_ID
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        writer, checkpoint = fixture.complete_checkpoint_and_keep_writer()
        handoff = fixture.publish_checkpoint_source(writer, checkpoint)
        self.assertIsNotNone(handoff.source)
        fixture.release_writer(handoff.successor_lease)
        reference = handoff.source
        generation = fixture.checkpoint_source_claim_id(reference).removeprefix("asr0a.")
        request = _request(generation)
        operation_id = hashlib.sha256(canonical_json_bytes({
            "mission_id": TOOL.DOT6_MISSION_ID, "generation_id": generation})).hexdigest()[:32]
        operation = fixture.root / "backup-transfer" / TOOL.DOT6_MISSION_ID
        operation.mkdir(parents=True, mode=0o700)
        release, release_sha = fixture.installed_release_fixture()
        original_preparation = transfer.ClaimedCheckpointPreparation
        original_hash_step = transfer.sha256_step
        hash_bytes, connections, admissions, budgets = [], [], [], []
        test = self

        def counted_hash(connection, state, chunk, final):
            hash_bytes.append(len(chunk))
            return original_hash_step(connection, state, chunk, final)

        def preparation_factory(signum):
            class SignalledPreparation(original_preparation):
                def __init__(self, **kwargs):
                    connection = kwargs["hash_connection"]
                    connections.append(connection)
                    admissions.append(kwargs["checkpoint_admission"])
                    test.assertEqual(kwargs["operation_id"], operation_id)
                    test.assertEqual(connection.execute("PRAGMA database_list").fetchone()[2], "")
                    test.assertIsInstance(connection._native_store_bridge, native_store.NativeConnection)
                    test.assertEqual(connection._native_store_bridge.library_sha256,
                                     os.environ["RH_NATIVE_INDEX_SHA256"])
                    super().__init__(**kwargs)

                def step(self, *, byte_budget):
                    budgets.append(byte_budget)
                    # A small unit exposes the actual CLI signal boundary, not
                    # a production chunk-size change or a throughput claim.
                    progress = super().step(byte_budget=4096)
                    test.assertEqual(progress["phase"], "source_hash")
                    test.assertIsNone(progress["source_export_sha256"])
                    with test.assertRaises(recovery.RecoveryError):
                        _ = self.source
                    with test.assertRaises(recovery.RecoveryError):
                        _ = self.export
                    test.assertFalse((operation / "export.json").exists())
                    test.assertTrue(callable(signal.getsignal(signum)))
                    signal.raise_signal(signum)
                    return progress

            return SignalledPreparation

        with ExitStack() as seams:
            seams.enter_context(patch.object(TOOL, "_asr0a_store", return_value=fixture.store))
            seams.enter_context(patch.object(TOOL, "MISSION_STATE_ROOT", fixture.root))
            seams.enter_context(patch.object(TOOL, "REPO_ROOT", release))
            seams.enter_context(patch.object(TOOL, "_read_owner_release_commit", return_value=release_sha))
            seams.enter_context(patch.object(TOOL, "_read_request", return_value=request))
            emitted = seams.enter_context(patch.object(TOOL, "_emit"))
            seams.enter_context(patch.object(store_module.WorkspaceStore, "_checkpoint_source_digest",
                side_effect=AssertionError("CLI repeated whole-source digest before preparation")))
            seams.enter_context(patch.object(transfer, "sha256_step", side_effect=counted_hash))
            arguments = ["owner-prepare-asr0a-export", "--request", "fixture.json", "--format", "json"]
            handlers = {number: signal.getsignal(number)
                        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
            source_identity = None
            prepared_bytes = None
            for index, signum in enumerate(handlers, 1):
                with self.subTest(signal=signum), patch.object(transfer, "ClaimedCheckpointPreparation",
                        preparation_factory(signum)):
                    self.assertEqual(TOOL.main(arguments), 1)
                error = emitted.call_args.args[0]
                self.assertEqual(error["errors"][0]["code"], "checkpoint_source_preparation_stopped")
                self.assertNotIn("export_sha256", error.get("data", {}))
                self.assertEqual({number: signal.getsignal(number) for number in handlers}, handlers)
                with self.assertRaises(sqlite3.ProgrammingError):
                    connections[-1].execute("SELECT 1")
                current = admissions[-1]
                self.assertGreater(current.metadata.byte_length, 3 * 4096)
                self.assertEqual(current.metadata.claim_id, "asr0a." + generation)
                if source_identity is None:
                    source_identity = current.file_identity
                    prepared_bytes = (operation / "prepared.json").read_bytes()
                self.assertEqual(current.file_identity, source_identity)
                self.assertEqual((operation / "prepared.json").read_bytes(), prepared_bytes)
                cursor = loads_strict_json_object((operation / "hash-cursor.json").read_bytes())
                self.assertEqual(cursor["offset"], index * 4096)
                self.assertIsNone(cursor["digest"])
                self.assertFalse((operation / "export.json").exists())
                self.assertTrue(current.metadata.path.exists())

            # Resume exactly the same request and claim through the real CLI.
            self.assertEqual(TOOL.main(arguments), 0)
            offer = emitted.call_args.args[0]["data"]
            export_raw = (operation / "export.json").read_bytes()
            export = loads_strict_json_object(export_raw)
            self.assertEqual(offer["operation_id"], operation_id)
            self.assertEqual(offer["export_sha256"], hashlib.sha256(export_raw).hexdigest())
            self.assertEqual(offer["checkpoint"], TOOL._asr0a_checkpoint(reference))
            self.assertEqual(export["checkpoint_source"], reference.source_binding_payload())
            self.assertEqual(sum(hash_bytes), reference.byte_length)
            self.assertEqual(budgets, [transfer.MAX_CHUNK] * 3)
            self.assertEqual({number: signal.getsignal(number) for number in handlers}, handlers)
            self.assertTrue(admissions[-1].metadata.path.exists())

            # Lost-response reentry uses the same terminal offer, without a
            # fourth source pass, different operation or claim replacement.
            self.assertEqual(TOOL.main(arguments), 0)
            self.assertEqual(emitted.call_args.args[0]["data"], offer)
            self.assertEqual((operation / "export.json").read_bytes(), export_raw)
            self.assertEqual(sum(hash_bytes), reference.byte_length)

    def test_export_verbs_receive_installed_runtime_before_dispatch(self):
        from test_release_native_runtime import ReleaseNativeRuntimeTests

        fixture = ReleaseNativeRuntimeTests("runTest")
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        for action, verb in (("prepare", "owner-prepare-asr0a-export"),
                             ("accept", "owner-accept-asr0a-receiver"),
                             ("finalize", "owner-finalize-asr0a-export")):
            with self.subTest(action=action):
                def dispatched(_arguments, _options, *, action):
                    fixture._assert_runtime()
                    self.assertEqual(action, expected_action)
                    return {}

                expected_action = action
                with (patch.object(TOOL, "REPO_ROOT", fixture.root),
                      patch.object(TOOL, "_run_owner_asr0a_export", side_effect=dispatched) as owner,
                      patch.object(TOOL, "_emit")):
                    self.assertEqual(TOOL.main([verb, "--request", "fixture.json", "--format", "json"]), 0)
                owner.assert_called_once()
                self.assertNotIn("RH_NATIVE_INDEX_LIBRARY", os.environ)
                self.assertNotIn("RH_NATIVE_INDEX_SHA256", os.environ)

    def test_foreign_export_mission_rejected_before_finalizer(self):
        generation = "checkpoint-1-" + "a" * 64
        request = _request(generation)
        operation_id = hashlib.sha256(canonical_json_bytes({
            "mission_id": TOOL.DOT6_MISSION_ID, "generation_id": generation})).hexdigest()[:32]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            operation = root / "backup-transfer" / TOOL.DOT6_MISSION_ID
            operation.mkdir(parents=True)
            store = SimpleNamespace(paths=SimpleNamespace(root_identity="fixture-root"))
            export = {"operation_id": operation_id, "claim_id": "asr0a." + generation,
                "checkpoint_source": {"source_root_identity": "fixture-root", "mission_id": "mission.foreign"},
                "release": {"sha": "f" * 40}}
            raw = canonical_json_bytes(export)
            (operation / "export.json").write_bytes(raw)
            request.update(export_sha256=hashlib.sha256(raw).hexdigest(), receiver={})
            with (patch.object(TOOL, "MISSION_STATE_ROOT", root),
                  patch.object(TOOL, "_read_request", return_value=request),
                  patch.object(TOOL, "_asr0a_store", return_value=store),
                  patch.object(TOOL, "_read_owner_release_commit", return_value="f" * 40),
                  patch.object(transfer, "finalize_claimed_checkpoint_export") as finalize):
                with self.assertRaisesRegex(ValueError, "ASR borrowed export identity differs"):
                    TOOL._run_owner_asr0a_export(SimpleNamespace(request="fixture.json"), OPTIONS, action="finalize")
                finalize.assert_not_called()


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "--full-chunk-child":
        raise SystemExit(_full_chunk_child(sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])))
    unittest.main()
