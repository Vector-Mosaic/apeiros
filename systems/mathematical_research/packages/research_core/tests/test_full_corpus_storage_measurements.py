"""Storage measurement guards; no native build or full Store fixture required."""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

for path in (Path(__file__).resolve().parent, Path(__file__).resolve().parents[1]):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from full_corpus_store_fixture import Progress, StorageSamples, read_json, workload_cas_accounting
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes
from research_core.workspace_paths import WorkspacePaths


class StorageMeasurementTests(unittest.TestCase):
    def test_progress_serializes_writer_and_main_checkpoints(self):
        with TemporaryDirectory() as temporary:
            progress = Progress(temporary)
            progress.phase(1, 4)
            start = threading.Barrier(2)
            def record_operations():
                start.wait(timeout=5)
                for ordinal in range(10):
                    progress.checkpoint("native_store", operations={
                        "context_create": {"owner_call_wall_seconds": ordinal}})
            def record_phases():
                start.wait(timeout=5)
                for ordinal in range(10):
                    progress.checkpoint("native_store", burst_wall_seconds=ordinal)
            with ThreadPoolExecutor(max_workers=2) as workers:
                futures = [workers.submit(record_operations), workers.submit(record_phases)]
                for future in futures:
                    future.result(timeout=10)
            retained = read_json(Path(temporary) / "progress.json")["partial_results"]
            measured = retained["arms"]["native_store"]["metrics"]
            self.assertEqual(measured["operations"]["context_create"]["owner_call_wall_seconds"], 9)
            self.assertEqual(measured["burst_wall_seconds"], 9)
            self.assertEqual(retained["comparison_qualified"], 0)

    def test_progress_retains_completed_work_across_arms_without_comparison_pass(self):
        with TemporaryDirectory() as temporary:
            progress = Progress(temporary)
            progress.phase(0, 1)
            progress.checkpoint("serial", import_wall_seconds=2.5)
            progress.checkpoint("serial", operations={"context_create": {
                "owner_acknowledged": 1, "outcome_committed": 1, "owner_call_wall_seconds": 3.5}})
            progress.checkpoint("serial", qualification_complete=1, burst_wall_seconds=4.5)
            progress.phase(1, 2)
            progress.checkpoint("native_store", conversion={"wall_seconds": 5.5})
            retained = read_json(Path(temporary) / "progress.json")["partial_results"]
            self.assertEqual(retained["comparison_qualified"], 0)
            self.assertEqual(retained["arms"]["serial"]["qualification_complete"], 1)
            self.assertEqual(retained["arms"]["serial"]["metrics"]["operations"]["context_create"]["owner_call_wall_seconds"], 3.5)
            self.assertEqual(retained["arms"]["native_store"]["qualification_complete"], 0)
            for value in ("source content", float("nan"), True):
                with self.assertRaises(ValueError):
                    progress.checkpoint("native_store", unsafe=value)
            self.assertEqual(read_json(Path(temporary) / "progress.json")["partial_results"], retained)

    def test_temporal_audit_and_registered_spool_survive_deletion_in_peak(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "workspace.sqlite"
            database.write_bytes(b"d" * 5)
            (root / "native-conversion-history.sqlite").write_bytes(b"h" * 13)
            (root / "native-conversion-history.sqlite-journal").write_bytes(b"j" * 3)
            (root / "native-unselected-audit.sqlite").write_bytes(b"x" * 100)
            samples = StorageSamples(database, root)
            spool = root / "rhx-temporal-source-exact" / "history.sqlite"
            spool.parent.mkdir()
            with samples.introduction_scratch(spool):
                spool.write_bytes(b"s" * 7)
                Path(str(spool) + "-journal").write_bytes(b"j" * 2)
                # No polling sample: the owner's final observation must retain
                # this spool before its enclosing TemporaryDirectory removes it.
            spool.unlink()
            Path(str(spool) + "-journal").unlink()
            result = samples.snapshot()
            self.assertEqual(result["audit_scratch_bytes"], 16)
            self.assertEqual(result["introduction_scratch_bytes"], 9)
            self.assertEqual(result["total_observed_bytes"], 30)

    def test_total_is_sample_sum_not_sum_of_different_category_peaks(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "workspace.sqlite"
            database.write_bytes(b"d" * 10)
            wal = Path(str(database) + "-wal")
            wal.write_bytes(b"w" * 20)
            samples = StorageSamples(database, root)
            samples.sample()
            wal.unlink()
            (root / "native-final-history.sqlite").write_bytes(b"h" * 40)
            result = samples.snapshot()
            self.assertEqual(result["wal_bytes"], 20)
            self.assertEqual(result["audit_scratch_bytes"], 40)
            self.assertEqual(result["total_observed_bytes"], 50)

    def test_cas_endpoint_counts_deduplicated_utf8_blob_paths_only(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = SimpleNamespace(paths=WorkspacePaths.from_root(root))
            payload = canonical_json_bytes({"value": {"content": "\u03b4"}})
            workload = SimpleNamespace(request=lambda _case, _known: SimpleNamespace(payload=payload))
            self.assertEqual(workload_cas_accounting(store, workload), {
                "candidate_blob_files": 1, "present_blob_files": 0, "blob_file_bytes": 0})
            content = "\u03b4".encode("utf-8")
            path = EvidenceCAS(store.paths).path_for_digest(hashlib.sha256(content).hexdigest())
            path.parent.mkdir(parents=True)
            path.write_bytes(content)
            (path.parent / "unrelated").write_bytes(b"x" * 100)
            self.assertEqual(workload_cas_accounting(store, workload), {
                "candidate_blob_files": 1, "present_blob_files": 1, "blob_file_bytes": 2})


if __name__ == "__main__":
    unittest.main()
