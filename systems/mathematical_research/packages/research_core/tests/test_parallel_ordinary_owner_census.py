"""Exercise the real Store's direct scopes and WAL with a deterministic native projection."""

from contextlib import closing, contextmanager
import hashlib
import itertools
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_core import frozen_ordinary_owner_census as census
from research_core import native_store, native_store_profile, workspace_store
from research_core import parallel_ordinary_owner_census as parallel
from research_core.workspace_paths import WorkspacePaths


NORMAL = "audit_normal_ordinary_owner_census"
FROZEN = "audit_frozen_ordinary_owner_census"
PROFILE = "1" * 64


def page(request, cut):
    op, role = request["op"], request["role"]
    roots = {"current": {"count": 9}, "events": {"count": 6}}
    total = {"current": 11, "events": 7}[role] if op == NORMAL else roots[role]["count"]
    pin = hashlib.sha256(f"{op}/{role}/{cut if op == NORMAL else 12}".encode()).hexdigest()
    start = request["offset"]
    if request["root_sha256"] != (pin if start else None):
        raise ValueError("incorrect role or source pin")
    end = min(total, start + request["limit"])
    result = {"role": role, "base_cut": 12, "projection_profile_digest": PROFILE,
              "root_sha256": pin, "total_rows": total, "roots": roots, "offset": start,
              "next_offset": end, "complete": end == total,
              "owner_sha256": sorted({hashlib.sha256(f"{op}/{role}/{i % 4}".encode()).hexdigest()
                                      for i in range(start, end)})}
    if op == NORMAL:
        result.update(snapshot_cut=cut, anchors=[[31 if role == "current" else 37, pin]])
    return result


class ParallelCensusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.output = root / "issuance"
        self.output.mkdir(mode=0o700)
        workspace = root / "workspace"
        workspace.mkdir(mode=0o700)
        self.store = workspace_store.WorkspaceStore(WorkspacePaths.from_root(workspace), "project")
        self.db = sqlite3.connect(self.store.paths.database, timeout=0)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE workspace_metadata(singleton,operating_mode,current_project_commit)")
        self.db.execute("INSERT INTO workspace_metadata VALUES(1, 'mission_runtime', 27)")
        self.db.commit()
        self.reads = []
        self.connections = []
        self.hook = lambda request, response: response
        self.enterContext(patch.object(parallel, "_reader_count", return_value=3))
        self.enterContext(patch.object(self.store, "read_metadata", self.metadata))
        self.enterContext(patch.object(workspace_store, "_owner_content_binding_at_cut", self.binding))
        self.enterContext(patch.object(native_store_profile, "index", self.index))

    @staticmethod
    def cut(connection):
        return connection.execute("SELECT current_project_commit FROM workspace_metadata").fetchone()[0]

    def metadata(self):
        with self.store.snapshot_connection() as connection:
            return {"current_project_commit": self.cut(connection), "root_identity": "test-store",
                    "current_root_digest": "2" * 64, "canonical_authority_digest": "3" * 64}

    def binding(self, connection, *, project_id, source_project_commit):
        self.assertEqual(project_id, "project")
        self.assertEqual(source_project_commit, self.cut(connection))
        return {"owner_content_index": {"root_digest": "4" * 64, "generation": source_project_commit}}

    def index(self, connection, descriptor, *, source_cut):
        thread = threading.get_ident()
        self.connections.append((thread, connection))
        self.assertEqual(descriptor["generation"], source_cut)

        def call(op, selected, request):
            self.assertEqual(threading.get_ident(), thread)
            self.assertEqual((op, selected), ("rhx_read", descriptor))
            self.assertIn(request["op"], (NORMAL, FROZEN))
            with self.store.snapshot_connection() as held:
                self.assertIs(held, connection)
            cut = self.cut(connection)
            self.assertEqual(cut, source_cut)
            self.reads.append((request["op"], request["role"], request["offset"], request["limit"]))
            return self.hook(request, page(request, cut))

        return SimpleNamespace(descriptor=descriptor, profile_digest=PROFILE,
                               bridge=SimpleNamespace(call=call, library_sha256="5" * 64))

    def issue(self, **kwargs):
        return parallel.generate_parallel(self.store, "project", self.output, release=None, limit=2, **kwargs)

    def starts(self):
        with closing(sqlite3.connect(self.output / "census.sqlite3")) as db:
            return [row[0] for row in db.execute("SELECT start FROM ranges WHERE role='normal.current' ORDER BY start")]

    def assert_closed(self):
        for _, connection in self.connections:
            with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                _ = connection.in_transaction

    def test_writer_advances_and_pages_finish_out_of_order_on_one_held_view(self):
        serial = self.output.parent / "serial"
        serial.mkdir(mode=0o700)
        expected = census.generate(lambda request: page(request, 27), serial, limit=2, include_normal=True)
        later = threading.Event()
        progress = []

        def reorder(request, response):
            if request["op"] == NORMAL and request["role"] == "current":
                if request["offset"] == 2:
                    self.assertTrue(later.wait(5))
                if request["offset"] == 4:
                    later.set()
            return response

        def report(row):
            progress.append(row)
            if row.get("through") == 2 and row["role"] == "current" and row["portion"] == "normal":
                self.db.execute("UPDATE workspace_metadata SET current_project_commit=28")
                self.db.commit()

        self.hook = reorder
        self.assertEqual(self.issue(progress=report), expected)
        self.assertTrue(later.is_set())
        self.assertEqual(self.cut(self.db), 28)
        self.assertEqual(len({t for t, _ in self.connections}), 3)
        self.assertEqual(len({id(c) for _, c in self.connections}), 3)
        self.assert_closed()
        self.assertEqual(len(set(self.reads)), len(self.reads))
        self.assertEqual({(op, role) for op, role, _, _ in self.reads},
                         {(op, role) for op in (NORMAL, FROZEN) for role in census.ROLES})
        self.assertEqual([r["through"] for r in progress if r.get("portion") == "normal" and r["role"] == "current"],
                         [2, 4, 6, 8, 10, 11])
        self.assertTrue(all(r["readers"] == 3 and r["pending"] < 3 and r["snapshot_cut"] == 27 for r in progress))
        for name in (census.ARTIFACT, "complete.json"):
            self.assertEqual((self.output / name).read_bytes(), (serial / name).read_bytes())

    def test_moving_start_refuses_before_writing_any_range(self):
        original = parallel._open_reader
        serial = itertools.count()
        changed = threading.Event()

        @contextmanager
        def move(store, project):
            first = next(serial) == 0
            if not first:
                self.assertTrue(changed.wait(5))
            with original(store, project) as reader:
                if first:
                    with closing(sqlite3.connect(store.paths.database, timeout=0)) as writer:
                        writer.execute("UPDATE workspace_metadata SET current_project_commit=28")
                        writer.commit()
                    changed.set()
                yield reader

        with patch.object(parallel, "_open_reader", move):
            with self.assertRaisesRegex(ValueError, "different Store snapshots"):
                self.issue()
        self.assertEqual(self.reads, [])
        self.assertEqual(list(self.output.iterdir()), [])
        self.assert_closed()

    def test_different_descriptor_at_same_cut_is_rejected(self):
        numbers = itertools.count()

        def different(*args, **kwargs):
            binding = self.binding(*args, **kwargs)
            binding["owner_content_index"]["root_digest"] = str(next(numbers)) * 64
            return binding

        with patch.object(workspace_store, "_owner_content_binding_at_cut", different):
            with self.assertRaisesRegex(ValueError, "different Store snapshots"):
                self.issue()
        self.assertEqual(self.reads, [])
        self.assert_closed()

    def test_interrupt_drains_only_pending_prefix_then_resumes_after_probe(self):
        def interrupt(row):
            if row.get("through", 0) >= 4:
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.issue(progress=interrupt)
        self.assertEqual(self.starts(), [0, 2, 4, 6])
        self.assertEqual(len(self.reads), 4)
        self.assertFalse((self.output / census.ARTIFACT).exists())
        self.assert_closed()
        self.reads.clear()
        self.issue()
        self.assertEqual(self.reads[0], (NORMAL, "current", 0, 1))
        self.assertEqual(sorted(start for op, role, start, _ in self.reads if (op, role) == (NORMAL, "current")),
                         [0, 8, 10])
        self.assert_closed()

    def test_stop_callback_preserves_prefix_and_rejects_resume_at_later_commit(self):
        stop = threading.Event()

        def report(row):
            if row.get("through") == 4:
                stop.set()

        with self.assertRaises(KeyboardInterrupt):
            self.issue(progress=report, stopped=stop.is_set)
        self.assertEqual(self.starts(), [0, 2, 4, 6])
        self.db.execute("UPDATE workspace_metadata SET current_project_commit=28")
        self.db.commit()
        self.reads.clear()
        with self.assertRaisesRegex(ValueError, "different roots or snapshot"):
            self.issue()
        self.assertEqual(self.starts(), [0, 2, 4, 6])
        self.assertEqual(self.reads, [(NORMAL, "current", 0, 1)])
        self.assert_closed()

    def test_open_error_or_early_stop_leaves_no_operation(self):
        with self.assertRaises(KeyboardInterrupt):
            self.issue(stopped=lambda: True)
        with patch.object(self.store, "read_metadata", side_effect=sqlite3.OperationalError("reader open")):
            with self.assertRaisesRegex(sqlite3.OperationalError, "reader open"):
                self.issue()
        self.assertEqual(list(self.output.iterdir()), [])

    def test_store_directory_cannot_be_the_issuance_lock(self):
        with self.assertRaisesRegex(ValueError, "directories must be separate"):
            parallel.generate_parallel(self.store, "project", self.store.paths.root, release=None)
        self.assertFalse(self.connections)
        self.assertFalse((self.store.paths.root / "census.sqlite3").exists())

    def test_read_error_preserves_ordered_prefix_and_unwinds_all_readers(self):
        def fail(request, response):
            if request["offset"] == 4:
                raise sqlite3.OperationalError("reader failure")
            return response

        self.hook = fail
        with self.assertRaisesRegex(sqlite3.OperationalError, "reader failure"):
            self.issue()
        self.assertEqual(self.starts(), [0, 2])
        self.assert_closed()
        self.hook = lambda request, response: response
        self.issue()
        self.assert_closed()

    def test_context_suppressing_worker_error_cannot_leave_an_unresolved_reply(self):
        original = parallel._open_reader

        @contextmanager
        def suppress(store, project):
            with original(store, project) as reader:
                try:
                    yield reader
                except sqlite3.OperationalError:
                    return

        def fail(request, response):
            raise sqlite3.OperationalError("suppressed failure")

        self.hook = fail
        with patch.object(parallel, "_open_reader", suppress):
            with self.assertRaisesRegex(RuntimeError, "exited before completing"):
                self.issue()
        self.assertEqual(self.starts(), [])
        self.assert_closed()

    def test_failed_transaction_exit_prevents_publication(self):
        original = parallel._open_reader

        @contextmanager
        def fail(store, project):
            with original(store, project) as reader:
                yield reader
            raise sqlite3.OperationalError("snapshot teardown")

        with patch.object(parallel, "_open_reader", fail):
            with self.assertRaisesRegex(sqlite3.OperationalError, "snapshot teardown"):
                self.issue()
        self.assertFalse((self.output / census.ARTIFACT).exists())
        self.assertFalse((self.output / "complete.json").exists())
        self.assert_closed()

    def test_wrong_prefetched_pin_cannot_enter_checkpoint(self):
        self.hook = lambda request, response: response | ({"root_sha256": "a" * 64} if request["offset"] == 4 else {})
        with self.assertRaisesRegex(ValueError, "changed during census"):
            self.issue()
        self.assertEqual(self.starts(), [0, 2])
        self.assert_closed()

    def test_release_cache_copied_without_inheriting_caller_connection(self):
        with native_store._request_native_library_admission():
            admission = native_store._REQUEST_LIBRARY_ADMISSION
            admission.get()[1]["selected"] = ("identity",)
            with self.store.direct_recovery_read_scope():
                scope = parallel._reader_context()
                self.assertIsNone(scope.run(self.store._direct_recovery_read_connection.get))
                self.assertEqual(scope.run(admission.get), admission.get())
                self.assertIsNot(scope.run(admission.get)[1], admission.get()[1])
