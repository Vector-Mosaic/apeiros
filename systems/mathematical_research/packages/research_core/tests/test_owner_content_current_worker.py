"""The serial Store writer authenticates a child proposal against its own transaction."""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import marshal
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.owner_content_access import OwnerContentDelta, SourceProjection
from research_core.operation_timing import capture_operation_timing
from research_core.owner_content_current_worker import close_current_tree, prepare_current_tree, take_current_tree
from research_core.owner_content_index import _page_engine
from research_core.owner_content_projection import PROFILE_SHA256, PROJECTION_FIELDS
from research_core.owner_content_storage import encode_page_bytes, frame_page_lifetime, page_reference_count
from research_core.workspace_schema import _connect_workspace


class OwnerContentCurrentWorkerTests(unittest.TestCase):
    scope = ("occurrence-experiment", "current")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "workspace.sqlite3"
        self.changes = {("owner", 1): ({"present": True}, None), ("owner", 19): (None, {"present": True})}
        with closing(_connect_workspace(self.database)) as connection:
            connection.execute("CREATE TABLE owner_content_index_node (node_digest TEXT PRIMARY KEY, node_kind TEXT, node_json BLOB)")
            tree = self._engine(connection)
            connection.execute("BEGIN IMMEDIATE")
            with tree.operation():
                ordinals = list(range(12)) + list(range(30, 270))
                entries = ((("owner", n), {"present": True}) for n in ordinals)
                self.root = tree._commit(tree._tree(self.scope, entries))
                self.assertEqual(self.root["kind"], "range-branch")
                self.first_leaf = tree._node(self.root, self.scope)["children"][0]["digest"]
            tree.replace_live_root(None, self.root)
            connection.commit()
            self.baseline = self._rows(connection)

    @staticmethod
    def _engine(connection):
        return _page_engine(connection, PROFILE_SHA256, ValueError,
                            compressed_storage=True, current_root_storage=True)

    @staticmethod
    def _rows(connection):
        return [tuple(row) for row in connection.execute(
            "SELECT node_digest,node_kind,node_json FROM owner_content_index_node ORDER BY node_digest")]

    @contextmanager
    def _transaction(self):
        with closing(_connect_workspace(self.database)) as connection:
            tree = self._engine(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                with tree.operation():
                    yield tree
            finally:
                connection.rollback()
            self.assertEqual(self._rows(connection), self.baseline)

    def _corrupt_first_leaf(self, tree):
        database = tree.packed.connection
        kind, previous = tree.packed._lifetime_row(self.first_leaf)
        self.assertEqual(kind, "range-cell")
        count = page_reference_count(previous)
        self.assertGreater(count, 0)
        changed = frame_page_lifetime(encode_page_bytes(b"{}", compressed=True), count)
        self.assertEqual(database.execute(
            "UPDATE owner_content_index_node SET node_json=? WHERE node_digest=? AND node_json=?",
            (changed, self.first_leaf, previous)).rowcount, 1)

    @contextmanager
    def _completed_proposal(self, tree):
        job = prepare_current_tree(tree, self.root, self.scope, self.changes)
        self.assertIsNotNone(job, "The writable workspace connection did not start the child")
        output = job.output
        try:
            self.assertEqual(job.process.wait(timeout=15), 0)
            yield job
        finally:
            close_current_tree(job)
        self.assertTrue(output.closed)

    def _serial(self, tree, changes):
        # A separate page engine over the same transaction supplies the serial
        # oracle. Its staged pages never enter the child result or writer cache.
        oracle = self._engine(tree.packed.connection)
        with oracle.operation():
            return oracle._edit(self.root, self.scope, changes)

    def test_completed_worker_matches_serial_pages(self):
        with self._transaction() as tree, self._completed_proposal(tree) as job:
            expected = self._serial(tree, self.changes)
            proposed = take_current_tree(job, self.root, self.scope, self.changes, tree)
            self.assertIsNotNone(proposed)
            successor, proofs, retained, reads = proposed
            self.assertEqual(successor, expected)
            self.assertIn(self.first_leaf, proofs)
            self.assertIn(successor["digest"], retained)
            self.assertGreater(reads, 0)
            with capture_operation_timing() as timing:
                actual = tree._join_current_tree(job, self.root, self.scope, self.changes)
            self.assertEqual(timing.snapshot()["index_current_worker_accepted"]["calls"], 1)
            tree._commit(actual)
            tree.replace_live_root(self.root, actual)
            content = dict(tree._items(actual, self.scope))
            self.assertNotIn(("owner", 1), content)
            self.assertEqual(content[("owner", 19)], {"present": True})

    def test_changed_original_leaf_is_rejected_even_if_already_cached(self):
        for warm in (False, True):
            with self.subTest(warm=warm), self._transaction() as tree, self._completed_proposal(tree) as job:
                if warm:
                    self.assertEqual(tree._get(self.root, self.scope, ("owner", 1)), {"present": True})
                self._corrupt_first_leaf(tree)
                marker = tree._write("range-position-vector", value={"inline": {"positions": [1]}})
                before = tree._pending[marker]
                with capture_operation_timing() as timing:
                    with self.assertRaisesRegex(ValueError, "authentication failed"):
                        tree._join_current_tree(job, self.root, self.scope, self.changes)
                self.assertEqual(timing.snapshot()["index_current_worker_fallback"]["calls"], 1)
                self.assertIs(tree._pending[marker], before)

    def test_partial_output_or_missing_pages_fall_back(self):
        for damage in ("truncated", "unverified read set", "missing reachable child"):
            with self.subTest(damage=damage), self._transaction() as tree, self._completed_proposal(tree) as job:
                expected = self._serial(tree, self.changes)
                successor, proofs, retained, reads = take_current_tree(job, self.root, self.scope, self.changes, tree)
                job.output.seek(0)
                original = job.output.read()
                if damage == "truncated":
                    wire = original[:len(original) // 2]
                else:
                    if damage == "unverified read set":
                        del proofs[self.first_leaf]
                    else:
                        child = next(digest for digest in retained if digest != successor["digest"])
                        del retained[child]
                    payload = marshal.dumps(("ready", successor, proofs, retained, reads))
                    # Keep the old digest on a modified read set. Separately
                    # simulate an intact response from a worker that omitted a
                    # reachable new page; the writer must check that closure.
                    tag = (hashlib.sha256(job.request_tag + payload).digest()
                           if damage == "missing reachable child" else original[-32:])
                    wire = payload + job.request_tag + tag
                job.output.seek(0)
                job.output.write(wire)
                job.output.truncate()
                job.output.flush()
                with capture_operation_timing() as timing:
                    actual = tree._join_current_tree(job, self.root, self.scope, self.changes)
                self.assertEqual(timing.snapshot()["index_current_worker_fallback"]["calls"], 1)
                self.assertEqual(actual, expected)
                tree._commit(actual)
                self.assertEqual(tree._get(actual, self.scope, ("owner", 19)), {"present": True})

    def test_join_uses_exact_writer_request(self):
        with self._transaction() as tree, self._completed_proposal(tree) as job:
            new_changes = {("owner", 5): ({"present": True}, None), ("owner", 22): (None, {"present": True})}
            with capture_operation_timing() as timing:
                actual = tree._join_current_tree(job, self.root, self.scope, new_changes)
            self.assertEqual(timing.snapshot()["index_current_worker_fallback"]["calls"], 1)
            self.assertEqual(actual, self._serial(tree, new_changes))
            tree._commit(actual)
            content = dict(tree._items(actual, self.scope))
            self.assertIn(("owner", 1), content)
            self.assertNotIn(("owner", 19), content)
            self.assertNotIn(("owner", 5), content)
            self.assertIn(("owner", 22), content)

    def test_unavailable_launcher_or_stopped_child_returns_to_serial_writer(self):
        with self._transaction() as tree:
            expected = self._serial(tree, self.changes)
            with patch("research_core.owner_content_current_worker.subprocess.Popen", side_effect=FileNotFoundError):
                job = prepare_current_tree(tree, self.root, self.scope, self.changes)
            self.assertIsNone(job)
            self.assertEqual(tree._join_current_tree(job, self.root, self.scope, self.changes), expected)

        if not hasattr(signal, "SIGSTOP"):
            return
        launch = subprocess.Popen

        def stopped_child(command, **options):
            child = launch([command[0], "-I", "-c", "import os,signal; os.kill(os.getpid(),signal.SIGSTOP)"], **options)
            try:
                pid, status = os.waitpid(child.pid, os.WUNTRACED)
                self.assertEqual(pid, child.pid)
                self.assertTrue(os.WIFSTOPPED(status))
            except BaseException:
                child.kill()
                child.wait()
                raise
            return child

        with self._transaction() as tree:
            with patch("research_core.owner_content_current_worker.subprocess.Popen", side_effect=stopped_child):
                job = prepare_current_tree(tree, self.root, self.scope, self.changes)
            self.assertIsNotNone(job)
            try:
                self.assertIsNone(job.process.poll())
                with capture_operation_timing() as timing:
                    actual = tree._join_current_tree(job, self.root, self.scope, self.changes)
                self.assertEqual(actual, expected)
                self.assertEqual(timing.snapshot()["index_current_worker_fallback"]["calls"], 1)
                self.assertEqual(job.process.poll(), -signal.SIGKILL)
                self.assertTrue(job.output.closed)
            finally:
                close_current_tree(job)

    def test_current_error_precedes_retained_event_failure_and_closes_child(self):
        with closing(_connect_workspace(self.database)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            tree = self._engine(connection)
            manifest = tree.empty_root(persist=True)
            tree.replace_live_root(None, manifest)
            connection.commit()
            self.baseline = self._rows(connection)

        fields = {variant: {field: "new lemma" for field in PROJECTION_FIELDS[variant]["context"]}
                  for variant in ("root", "delegated")}
        source = SourceProjection("project.test", "mission.worker", "context", "ctx",
                                  1, "a" * 64, 1, {}, fields, selected_at_commit=1)
        delta = OwnerContentDelta(added_current=(source,), added_retained=(source,))
        jobs = []

        def prepare(engine, root, scope, changes):
            job = prepare_current_tree(engine, root, scope, changes)
            self.assertIsNotNone(job)
            jobs.append(job)
            return job

        def retained_error(engine, roots, *_):
            job, = jobs
            self.assertEqual(job.process.wait(timeout=15), 0)
            # The child's current input is already frozen. Damage it privately
            # before the other projection fails inside the same real write.
            digest = roots["current"]["digest"]
            kind, previous = engine.packed._lifetime_row(digest)
            self.assertEqual(kind, "range-cell")
            damaged = frame_page_lifetime(encode_page_bytes(b"{}", compressed=True), page_reference_count(previous))
            engine.packed.connection.execute(
                "UPDATE owner_content_index_node SET node_json=? WHERE node_digest=?", (damaged, digest))
            raise RuntimeError("retained events failed")

        with self._transaction() as tree:
            with patch("research_core.owner_content_pages.prepare_current_tree", new=prepare), patch.object(
                    type(tree), "_edit_retained_events", new=retained_error):
                with self.assertRaisesRegex(ValueError, "authentication failed"):
                    tree.replace_source(manifest, delta)
            job, = jobs
            self.assertIsNotNone(job.process.poll())
            self.assertTrue(job.output.closed)
