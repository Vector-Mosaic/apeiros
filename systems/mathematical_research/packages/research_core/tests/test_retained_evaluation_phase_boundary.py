"""Invocation-only admission before expensive temporal-span expansion.

Run on RH staging. Literal independent facts exercise actual derivation, SQLite
transactions, the qualifier composer, driver and retained readbacks. The small
driver fixture doubles artifact/native custody, not the derivation or stopping
path; it is neither sealed-artifact admission nor full-scale timing evidence.
"""
from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager, nullcontext
from copy import deepcopy
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import retained_rebuild as rebuild  # noqa: E402
from research_core import retained_rebuild_evaluation as evaluation  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.retained_rebuild_contract import (  # noqa: E402
    RebuildContractError, evaluation_binding_digest, project_qualification,
    validate_evaluation_progress, validate_evaluation_result, validate_qualification,
)
from research_core.retained_rebuild_job import RetainedJob, StopControl, initial_state  # noqa: E402
from research_core.retained_rebuild_qualification import RetainedQualification  # noqa: E402
from research_core.retained_rebuild_verify import (  # noqa: E402
    RetainedVerifier, VerificationError, _key, admit_derivation_boundary,
)
from test_retained_rebuild_evaluation import completed_fixture  # noqa: E402


def semantic_binding():
    return {"request_sha256": "a" * 64,
            "target_descriptor": {"fixture": "phase-boundary"},
            "project_id": "project", "source_cut": 17, "target_cut": 18}


def populate(verifier):
    # Distinct literal facts: R1 = a/b/ab/ba/aba; R2 = a/aa.
    # Three selections produce (1+5) + (1+2) + (1+5) = 15 rows,
    # independent of native output and lower than the scalar upper bound 27.
    for revision, chunks in ((2, (b"aa",)), (1, (b"ab", b"a"))):
        key = verifier.add_source({
            "project_id": verifier.binding["project_id"], "mission_id": "mission",
            "variant": "root", "kind": "evidence", "identity": "owner",
            "revision": revision, "payload_digest": "c" * 64, "origin_commit": 0,
            "source_origin_commit": None, "selected_at_commit": None,
            "retired_at_commit": None, "inventory_metadata": {},
        }, current=revision == 1)
        offset = 0
        for ordinal, body in enumerate(chunks):
            verifier.add_field_chunk(key, "body", offset=offset, body=body,
                                     final=ordinal + 1 == len(chunks))
            offset += len(body)
    for cut, revision in ((0, 1), (2, 2), (5, 1)):
        verifier.add_selection("evidence", "owner", "", cut, revision)
    verifier.finish_sources()


def snapshot(connection):
    schema = tuple(connection.execute("SELECT name,type,sql FROM sqlite_master ORDER BY name"))
    tables = tuple((name, tuple(sorted(connection.execute(f'SELECT * FROM "{name}"'), key=repr)))
                   for name, kind, _ in schema if kind == "table" and not name.startswith("sqlite_"))
    return schema, tables


def private_connection(path):
    connection = sqlite3.connect(path, isolation_level=None)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=FULL")
    return connection


def derivation_composer(connection, binding, evaluation_binding):
    """Actual derive composer, with prior scientific custody explicitly doubled."""
    qualifier = RetainedQualification.__new__(RetainedQualification)
    qualifier.db, qualifier.evaluation = connection, evaluation_binding
    qualifier.binding = {"completion_sha256": "b" * 64, **binding}
    qualifier.semantic = RetainedVerifier(connection, {name: binding[name] for name in (
        "request_sha256", "target_descriptor", "project_id", "source_cut", "target_cut")})
    qualifier._guard = Mock()
    qualifier.preservation = qualifier.cas = None
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name='rq_state'").fetchone() is None:
        populate(qualifier.semantic)
        connection.execute("CREATE TABLE rq_state(singleton INTEGER PRIMARY KEY,state BLOB NOT NULL)")
        connection.execute("INSERT INTO rq_state VALUES(1,?)", (canonical_json_bytes({
            "phase": "derive", "units": 0, "components": {},
            "source_authenticated_sha256": "d" * 64,
            "introduction_authenticated": True, "qualification_sha256": None,
        }),))
    return qualifier


class DerivationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "verification.sqlite3"
        self.db = private_connection(self.path)
        self.db.execute("BEGIN")
        self.verifier = RetainedVerifier(self.db, semantic_binding())
        populate(self.verifier)

    def tearDown(self):
        self.db.close()
        self.directory.cleanup()

    def test_256_unit_batch_crosses_selection_boundary_without_one_span_row(self):
        with patch.object(self.verifier, "_derive_span", wraps=self.verifier._derive_span) as expand:
            progress = self.verifier.derive_step(max_units=256, stop_before="derive_spans")
        expand.assert_not_called()
        self.assertEqual(progress["phase"], "derive_spans")
        self.assertEqual((progress["selections"], progress["selections_complete"], progress["spans"]), (3, 3, 3))
        self.assertEqual((progress["span_rows"], progress["span_rows_total"], progress["span_rows_upper_bound"]), (0, 15, 27))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_interval").fetchone()[0], 0)
        facts = {json.loads(key)[-1]: count for key, count in self.db.execute("SELECT key_json,fact_count FROM rv_source")}
        self.assertEqual(facts, {1: 5, 2: 2})
        self.assertEqual(sum(1 + facts[revision] for revision in (1, 2, 1)), progress["span_rows_total"])

    def test_committed_boundary_reopens_without_binding_change_then_resumes(self):
        stopped = self.verifier.derive_step(max_units=256, stop_before="derive_spans")
        bound = bytes(self.db.execute("SELECT binding FROM rv_state").fetchone()[0])
        self.db.execute("COMMIT")
        self.db.close()
        self.db = private_connection(self.path)
        self.db.execute("BEGIN")
        self.verifier = RetainedVerifier(self.db, semantic_binding())
        before = snapshot(self.db)
        self.assertEqual(self.verifier.derive_step(max_units=256, stop_before="derive_spans"), stopped)
        self.assertEqual(snapshot(self.db), before)
        resumed = self.verifier.derive_step(max_units=256)
        self.assertEqual(resumed["phase"], "observe")
        self.assertEqual((resumed["span_rows"], resumed["span_rows_total"]), (15, 15))
        self.assertEqual(bytes(self.db.execute("SELECT binding FROM rv_state").fetchone()[0]), bound)

    def test_uncommitted_boundary_rollback_restores_selection_cursor_and_denominator(self):
        self.db.execute("COMMIT")
        before = snapshot(self.db)
        self.db.execute("BEGIN")
        first = self.verifier.derive_step(max_units=256, stop_before="derive_spans")
        self.db.execute("ROLLBACK")
        self.assertEqual(snapshot(self.db), before)
        self.db.execute("BEGIN")
        self.verifier = RetainedVerifier(self.db, semantic_binding())
        self.assertEqual(self.verifier.derive_step(max_units=256, stop_before="derive_spans"), first)

    def test_early_stop_or_deadline_is_not_a_reached_boundary(self):
        before = snapshot(self.db)
        for options in ({"stop_requested": lambda: True}, {"deadline_monotonic": 0}):
            with self.subTest(options=tuple(options)):
                progress = self.verifier.derive_step(max_units=256, stop_before="derive_spans", **options)
                self.assertEqual(progress["phase"], "derive_relation")
                self.assertEqual(progress["span_rows_total"], 0)
                self.assertEqual(snapshot(self.db), before)

    def test_admission_rejects_each_crossed_or_old_boundary_without_sqlite_change(self):
        self.verifier.derive_step(max_units=256, stop_before="derive_spans")
        self.db.execute("COMMIT")
        for mode in ("past_phase", "span_counter", "expected_interval", "old_schema", "unknown_policy"):
            with self.subTest(mode=mode):
                self.db.execute("BEGIN")
                if mode == "past_phase":
                    state = self.verifier._state()
                    state["phase"] = "observe"
                    self.verifier._save(state)
                elif mode == "span_counter":
                    work = self.verifier._cursor("semantic_work")
                    work["span_rows"] = 1
                    self.verifier._set_cursor("semantic_work", work)
                elif mode == "expected_interval":
                    self.verifier._raw_interval("expected", ["head", "project", "mission", "root", "evidence"],
                        "owner", ["project", "mission", "root", "evidence", "owner", 1], 0, 2)
                elif mode == "old_schema":
                    self.db.execute("UPDATE rv_state SET version=1")
                before, changes = snapshot(self.db), self.db.total_changes
                with self.assertRaises(VerificationError):
                    admit_derivation_boundary(self.db, "unknown" if mode == "unknown_policy" else "derive_spans")
                self.assertEqual(self.db.total_changes, changes)
                self.assertEqual(snapshot(self.db), before)
                self.db.execute("ROLLBACK")

    def test_composer_forwards_policy_and_exact_remaining_work(self):
        # Reuse the prepared semantic source, not a second expectation oracle.
        self.db.execute("CREATE TABLE rq_state(singleton INTEGER PRIMARY KEY,state BLOB NOT NULL)")
        self.db.execute("INSERT INTO rq_state VALUES(1,?)", (canonical_json_bytes({
            "phase": "derive", "units": 0, "components": {}, "source_authenticated_sha256": "d" * 64,
            "introduction_authenticated": True, "qualification_sha256": None,
        }),))
        qualifier = derivation_composer(self.db, semantic_binding(), {"action": "evaluation-qualify"})
        status = qualifier.step({"max_units": 256, "max_bytes": 4096}, stop_before="derive_spans")
        self.assertEqual((status["phase"], status["subphase"]), ("derive", "derive_spans"))
        self.assertEqual(status["work"], {"unit": "derived_interval_rows", "completed_units": 0,
            "total_units": 15, "pending_units": 15, "read_bytes": None, "written_bytes": None})
        self.assertFalse(status["qualification_complete"])
        self.assertIsNone(status["qualification_sha256"])

    def test_later_composer_phase_without_semantic_tables_is_not_fresh_work(self):
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as database:
            database.execute("CREATE TABLE rq_state(singleton INTEGER PRIMARY KEY,state BLOB NOT NULL)")
            database.execute("INSERT INTO rq_state VALUES(1,?)", (canonical_json_bytes({"phase": "relation"}),))
            before, changes = snapshot(database), database.total_changes
            with self.assertRaises(VerificationError):
                admit_derivation_boundary(database, "derive_spans")
            self.assertEqual(snapshot(database), before)
            self.assertEqual(database.total_changes, changes)
            self.assertIsNone(database.execute("SELECT 1 FROM sqlite_master WHERE name='rv_state'").fetchone())


class SourceKeyWidthTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "verification.sqlite3"
        self.db = private_connection(self.path)
        self.db.execute("BEGIN")
        self.verifier = RetainedVerifier(self.db, semantic_binding())

    def tearDown(self):
        self.db.close()
        self.directory.cleanup()

    @staticmethod
    def metadata(identity, revision=1):
        return {"project_id": "project", "mission_id": "mission\0\U00010000",
                "variant": "root", "kind": "evidence", "identity": identity,
                "revision": revision, "payload_digest": "c" * 64, "origin_commit": 0,
                "source_origin_commit": None, "selected_at_commit": None,
                "retired_at_commit": None, "inventory_metadata": {}}

    def reopen(self):
        self.db.close()
        self.db = private_connection(self.path)
        self.db.execute("BEGIN")
        self.verifier = RetainedVerifier(self.db, semantic_binding())

    def test_fresh_intake_earns_exact_encoded_maximum_not_text_or_json_width(self):
        self.assertEqual(self.verifier.progress()["max_source_key_bytes"], 0)
        expected = 0
        for identity, revision in (("a", 1), ("\0\U00010000" * 20, 2**100), ("short", 2)):
            metadata = self.metadata(identity, revision)
            key = self.verifier.add_source(metadata, current=True, retained=False)
            encoded = _key(key)
            expected = max(expected, len(encoded))
            self.assertEqual(self.db.execute("SELECT length(key) FROM rv_source WHERE key=?", (encoded,)).fetchone()[0], len(encoded))
            self.assertEqual(self.verifier.progress()["max_source_key_bytes"], expected)
            # Re-observation and later retained admission do not change width.
            self.verifier.add_source(metadata, current=True, retained=False)
            self.verifier.add_source(metadata, retained=True)
            self.assertEqual(self.verifier.progress()["max_source_key_bytes"], expected)
        self.assertGreater(expected, len("\0\U00010000" * 20))
        self.assertNotEqual(expected, len(canonical_json_bytes([
            "project", "mission\0\U00010000", "root", "evidence", "\0\U00010000" * 20, 2**100])))

    def test_width_and_source_insertion_rollback_together_then_cold_reopen(self):
        key = self.verifier.add_source(self.metadata("small"))
        expected = len(_key(key))
        self.db.execute("COMMIT")
        self.db.execute("BEGIN")
        wider = self.verifier.add_source(self.metadata("much-wider-\U00010000" * 32))
        self.assertEqual(self.verifier.progress()["max_source_key_bytes"], len(_key(wider)))
        self.db.execute("ROLLBACK")
        self.reopen()
        self.assertEqual(self.verifier.progress()["max_source_key_bytes"], expected)
        self.assertEqual(self.verifier.progress()["sources"], 1)
        self.assertIsNone(self.db.execute("SELECT 1 FROM rv_source WHERE key=?", (_key(wider),)).fetchone())
        self.verifier.add_source(self.metadata("much-wider-\U00010000" * 32))
        self.db.execute("COMMIT")
        self.reopen()
        self.assertEqual(self.verifier.progress()["max_source_key_bytes"], len(_key(wider)))

    def test_historical_missing_metric_stays_unknown_after_new_sources_and_reopen(self):
        self.verifier.add_source(self.metadata("prior-wide-\U00010000" * 32))
        work = self.verifier._cursor("semantic_work")
        del work["max_source_key_bytes"]
        self.verifier._set_cursor("semantic_work", work)
        self.db.execute("COMMIT")
        self.reopen()
        self.assertNotIn("max_source_key_bytes", self.verifier.progress())
        for identity in ("short-new", "even-wider-new-\U00010000" * 64):
            self.verifier.add_source(self.metadata(identity))
            self.assertNotIn("max_source_key_bytes", self.verifier._cursor("semantic_work"))
        self.db.execute("COMMIT")
        self.reopen()
        self.verifier.finish_sources(include_timeline=False)
        context = project_qualification("derive", self.verifier.progress())
        self.assertIsNone(context["max_source_key_bytes"])
        self.assertEqual(validate_qualification(context), context)

    def test_closed_projection_preserves_optional_historical_and_unknown_metric(self):
        key = self.verifier.add_source(self.metadata("measured-\U00010000"))
        self.verifier.finish_sources(include_timeline=False)
        context = project_qualification("derive", self.verifier.progress())
        self.assertEqual(context["max_source_key_bytes"], len(_key(key)))
        historical = {name: value for name, value in context.items() if name != "max_source_key_bytes"}
        self.assertEqual(validate_qualification(historical), historical)
        self.assertNotIn("max_source_key_bytes", validate_qualification(historical))
        unknown = {**context, "max_source_key_bytes": None}
        self.assertEqual(validate_qualification(unknown), unknown)
        for invalid in (-1, True, "128", 1.5):
            with self.subTest(invalid=invalid), self.assertRaises(RebuildContractError):
                validate_qualification({**context, "max_source_key_bytes": invalid})


class EvaluationBoundaryTests(unittest.TestCase):
    @contextmanager
    def fixture(self):
        request, descriptor, completion, binding = completed_fixture()
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            state = root / "evaluation-state"
            (state / "work").mkdir(parents=True)
            database = root / "workspace.sqlite3"
            with closing(sqlite3.connect(database, isolation_level=None)) as connection:
                connection.execute("BEGIN")
                RetainedJob.initialize(connection, request)
                durable = {**initial_state(), "built": True, "completion": completion, "phase": "built",
                    "components": {"closure": {"descriptor": descriptor}, "source": {"frozen": {"closure_sha256": "1" * 64}}}}
                connection.execute("UPDATE rhx_rebuild_job SET state_json=?", (canonical_json_bytes(durable).decode(),))
                connection.execute("CREATE TABLE rhx_store_profile(singleton INTEGER PRIMARY KEY,witness_json TEXT)")
                connection.execute("INSERT INTO rhx_store_profile VALUES(1,'{}')")
                connection.execute("COMMIT")
            source_path = root / "source.sqlite3"
            with closing(sqlite3.connect(source_path)) as source:
                source.execute("CREATE TABLE fixture(value INTEGER)")
            layout = SimpleNamespace(root=root, workspace=SimpleNamespace(root=root, database=database, root_identity=[1, 2]),
                                     work=root / "original-work", require_disk_headroom=Mock())
            bridge = SimpleNamespace(profile_digest=descriptor["projection_profile_digest"], library_sha256=binding["native_sha256"])
            stack.enter_context(patch.object(evaluation, "_admit", return_value=(request, layout, state, binding, {})))
            stack.enter_context(patch.object(evaluation, "open_target", side_effect=lambda *_a, **_k:
                sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True, isolation_level=None)))
            stack.enter_context(patch.object(evaluation, "bridge_for", return_value=bridge))
            stack.enter_context(patch.object(evaluation, "_bind_files"))
            stack.enter_context(patch.object(evaluation, "acquire_kernel_lease", return_value=nullcontext()))
            stack.enter_context(patch("research_core.retained_rebuild_execution.verify_completion_execution"))
            stack.enter_context(patch("research_core.retained_rebuild_extraction.verify_frozen", return_value=nullcontext(object())))
            stack.enter_context(patch.object(rebuild, "verify_sealed"))
            stack.enter_context(patch.object(rebuild, "read_bound_manifest", return_value=object()))
            stack.enter_context(patch.object(rebuild.schema, "open_immutable_snapshot_connection", side_effect=lambda *_:
                sqlite3.connect(source_path.as_uri() + "?mode=ro&immutable=1", uri=True, isolation_level=None)))
            stack.enter_context(patch.object(rebuild, "connect_working", side_effect=lambda path, **_: private_connection(path)))
            stack.enter_context(patch.object(rebuild, "attach"))
            stack.enter_context(patch.object(rebuild, "bridge_for", return_value=bridge))
            stack.enter_context(patch.object(rebuild, "NativeIndex", return_value=object()))
            stack.enter_context(patch.object(RetainedQualification, "open", side_effect=lambda _source, _target, db, **kw:
                derivation_composer(db, kw["binding"], kw["evaluation"])))
            yield SimpleNamespace(root=root, state=state, database=database, layout=layout, binding=binding)

    @staticmethod
    def invoke(fixture, attempt, **kwargs):
        return evaluation.execute("evaluation-qualify", fixture.root / "request.json", fixture.root / "state",
                                  fixture.root / "evaluation", attempt * 32, **kwargs)

    def test_driver_commits_before_boundary_observation_and_retains_valid_progress_result(self):
        with self.fixture() as fixture:
            target_before = fixture.database.read_bytes()
            binding_before = canonical_json_bytes(fixture.binding)
            observed = []
            original = rebuild._qualification_observation
            def observe(job, status):
                self.assertFalse(job.stop_before_reached)
                self.assertFalse(job.stop.requested)
                # A separate reader must already see the completed selection
                # cursor and zero expanded rows when observation is published.
                with closing(sqlite3.connect(fixture.state / "work" / "verification.sqlite3")) as saved:
                    self.assertEqual(json.loads(saved.execute("SELECT state FROM rv_state").fetchone()[0])["phase"], "derive_spans")
                    self.assertEqual(saved.execute("SELECT COUNT(*) FROM rv_interval").fetchone()[0], 0)
                observed.append(status)
                original(job, status)
            with patch.object(rebuild, "_qualification_observation", side_effect=observe):
                result = self.invoke(fixture, "a", stop_before="derive_spans")
            self.assertEqual(len(observed), 1)
            self.assertEqual(validate_evaluation_result(result), result)
            self.assertEqual((result["status"], result["stop_before"], result["stop_before_reached"]),
                             ("stopped", "derive_spans", True))
            self.assertTrue(result["diagnostics_complete"])
            self.assertFalse(result["qualification_complete"])
            self.assertEqual(result["core"]["checkpoint"]["owner"], "verification")
            progress = json.loads((fixture.state / "attempt-progress" / ("a" * 32 + ".json")).read_bytes())
            self.assertEqual(validate_evaluation_progress(progress), progress)
            self.assertEqual((progress["status"], progress["stage"], progress["stop_before_reached"]),
                             ("stopped", "verify_derive", True))
            self.assertEqual(json.loads((fixture.state / "attempt-results" / ("a" * 32 + ".json")).read_bytes()), result)
            self.assertEqual(fixture.database.read_bytes(), target_before)
            self.assertEqual(canonical_json_bytes(fixture.binding), binding_before)
            self.assertFalse(fixture.layout.work.exists())
            # A fresh flagless attempt reopens the same private work/binding.
            # Stop after actual derivation completes; do not fake native audit.
            def stop_after_derivation(job, status):
                original(job, status)
                self.assertEqual(status["phase"], "relation")
                job.stop.request()
            with patch.object(rebuild, "_qualification_observation", side_effect=stop_after_derivation):
                resumed = self.invoke(fixture, "b")
            self.assertEqual(resumed["status"], "stopped")
            self.assertNotIn("stop_before", resumed)
            self.assertNotIn("stop_before_reached", resumed)
            self.assertEqual(resumed["evaluation_binding_sha256"], result["evaluation_binding_sha256"])
            with closing(sqlite3.connect(fixture.state / "work" / "verification.sqlite3")) as saved:
                work = json.loads(saved.execute("SELECT value FROM rv_cursor WHERE name='semantic_work'").fetchone()[0])
                self.assertEqual((work["span_rows"], work["span_rows_total"]), (15, 15))
            self.assertEqual(fixture.database.read_bytes(), target_before)
            self.assertEqual(evaluation_binding_digest(fixture.binding), result["evaluation_binding_sha256"])

    def test_early_signal_and_derivation_error_do_not_claim_the_boundary(self):
        with self.fixture() as fixture:
            stop = StopControl()
            stop.request()
            early = self.invoke(fixture, "a", stop_before="derive_spans", stop=stop)
            self.assertEqual(early["status"], "stopped")
            self.assertFalse(early["stop_before_reached"])
            self.assertFalse((fixture.state / "work" / "verification.sqlite3").exists())
            with patch.object(RetainedVerifier, "_derive_selection", side_effect=VerificationError("fixture failure")):
                failed = self.invoke(fixture, "b", stop_before="derive_spans")
            self.assertEqual(failed["status"], "failed")
            self.assertFalse(failed["stop_before_reached"])
            self.assertFalse(failed["qualification_complete"])
            self.assertEqual(validate_evaluation_result(failed), failed)

    @unittest.skipUnless(os.name == "posix", "requires RH staging POSIX signal semantics")
    def test_actual_sigterm_stops_then_cold_resumes_without_repeating_durable_work(self):
        with self.fixture() as fixture:
            target_before = fixture.database.read_bytes()
            stop = StopControl()
            previous_handler = signal.getsignal(signal.SIGTERM)
            first_rows, resumed_rows = [], []
            original_span = RetainedVerifier._derive_span
            original_interval = RetainedVerifier._raw_interval
            def record_into(rows):
                def record(verifier, side, term, owner, value, born, end, **kwargs):
                    rows.append(canonical_json_bytes([side, term, owner, value, born, end]))
                    return original_interval(verifier, side, term, owner, value, born, end, **kwargs)
                return record
            def signal_after_admitted_span(verifier, work):
                more = original_span(verifier, work)
                self.assertEqual(work["span_rows"], 1)
                # execute() has installed this exact shared StopControl. Do
                # not send a signal unless its scoped handler is present.
                self.assertTrue(callable(signal.getsignal(signal.SIGTERM)))
                self.assertIsNot(signal.getsignal(signal.SIGTERM), previous_handler)
                os.kill(os.getpid(), signal.SIGTERM)
                self.assertTrue(stop.requested)
                self.assertEqual(stop.signal_number, signal.SIGTERM)
                return more
            with patch.object(RetainedVerifier, "_derive_span", new=signal_after_admitted_span), \
                    patch.object(RetainedVerifier, "_raw_interval", new=record_into(first_rows)):
                stopped = self.invoke(fixture, "a", stop=stop)
            self.assertIs(signal.getsignal(signal.SIGTERM), previous_handler)
            self.assertEqual(validate_evaluation_result(stopped), stopped)
            self.assertEqual(stopped["status"], "stopped")
            self.assertTrue(stopped["diagnostics_complete"])
            self.assertFalse(stopped["qualification_complete"])
            self.assertNotIn("stop_before", stopped)
            self.assertNotIn("stop_before_reached", stopped)
            self.assertEqual(len(first_rows), 1)
            transaction = stopped["core"]["measurements"]["transactions"]["verification"]
            self.assertEqual((transaction["calls"], transaction["committed"], transaction["rolled_back"], transaction["unknown"]),
                             (1, 1, 0, 0))
            path = fixture.state / "work" / "verification.sqlite3"
            # execute/_qualify have closed their connections. Observe durable
            # state through a new connection before the next invocation.
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as saved:
                state = json.loads(saved.execute("SELECT state FROM rv_state").fetchone()[0])
                work = json.loads(saved.execute("SELECT value FROM rv_cursor WHERE name='semantic_work'").fetchone()[0])
                bound = bytes(saved.execute("SELECT binding FROM rv_state").fetchone()[0])
                self.assertEqual(state["phase"], "derive_spans")
                self.assertLessEqual(state["units"], 256)
                self.assertEqual((work["span_rows"], work["span_rows_total"]), (1, 15))
                self.assertEqual(saved.execute("SELECT COUNT(*) FROM rv_interval").fetchone()[0], 1)
            retained_result = fixture.state / "attempt-results" / ("a" * 32 + ".json")
            retained_bytes = retained_result.read_bytes()
            self.assertEqual(json.loads(retained_bytes), stopped)
            progress = json.loads((fixture.state / "attempt-progress" / ("a" * 32 + ".json")).read_bytes())
            self.assertEqual(validate_evaluation_progress(progress), progress)
            self.assertEqual((progress["status"], progress["core"]["qualification"]["span_rows"]), ("stopped", 1))
            observe = rebuild._qualification_observation
            def stop_before_native_observation(job, status):
                observe(job, status)
                self.assertEqual(status["phase"], "relation")
                job.stop.request()  # This fixture does not counterfeit a native audit.
            with patch.object(RetainedVerifier, "_raw_interval", new=record_into(resumed_rows)), \
                    patch.object(rebuild, "_qualification_observation", side_effect=stop_before_native_observation):
                resumed = self.invoke(fixture, "b")
            self.assertEqual(resumed["status"], "stopped")
            self.assertEqual(resumed["evaluation_binding_sha256"], stopped["evaluation_binding_sha256"])
            self.assertEqual(len(resumed_rows), 14)
            self.assertFalse(set(first_rows).intersection(resumed_rows))
            self.assertEqual(len(set(first_rows + resumed_rows)), 15)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as saved:
                work = json.loads(saved.execute("SELECT value FROM rv_cursor WHERE name='semantic_work'").fetchone()[0])
                self.assertEqual((work["span_rows"], work["expected_normalized_rows"]), (15, 15))
                self.assertEqual(bytes(saved.execute("SELECT binding FROM rv_state").fetchone()[0]), bound)
            self.assertEqual(retained_result.read_bytes(), retained_bytes)
            self.assertEqual(fixture.database.read_bytes(), target_before)

    def test_already_crossed_startup_rejection_has_no_private_mutation_or_attempt_readback(self):
        with self.fixture() as fixture:
            path = fixture.state / "work" / "verification.sqlite3"
            with closing(private_connection(path)) as saved:
                saved.execute("BEGIN")
                verifier = RetainedVerifier(saved, semantic_binding())
                populate(verifier)
                verifier.derive_step(max_units=256)
                saved.execute("COMMIT")
                before = snapshot(saved)
            database_before = path.read_bytes()
            with patch.object(rebuild, "connect_working") as writable:
                with self.assertRaises(VerificationError):
                    self.invoke(fixture, "a", stop_before="derive_spans")
                writable.assert_not_called()
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as saved:
                self.assertEqual(snapshot(saved), before)
            # Normal read-only WAL opens may create SQLite coordination
            # sidecars; this admission must not mutate durable verifier data.
            self.assertEqual(path.read_bytes(), database_before)
            for name in ("progress.json", "result.json", "attempt-progress", "attempt-results"):
                self.assertFalse((fixture.state / name).exists())

    def test_unknown_policy_and_wrong_action_reject_before_admission(self):
        with patch.object(evaluation, "_admit") as admitted:
            for action, policy in (("evaluation-qualify", "timeline"), ("evaluation-qualify", True),
                                   ("evaluation-inspect", "derive_spans"),
                                   ("evaluation-fixture-oracle", "derive_spans")):
                with self.subTest(action=action, policy=policy), self.assertRaises(RebuildContractError):
                    evaluation.execute(action, Path("request"), Path("job"), Path("evaluation"),
                                       "a" * 32, stop_before=policy)
            admitted.assert_not_called()

    def test_contract_rejects_unearned_or_inconsistent_boundary_claims(self):
        with self.fixture() as fixture:
            result = self.invoke(fixture, "a", stop_before="derive_spans")
            progress = json.loads((fixture.state / "progress.json").read_bytes())
            for original, validator in ((result, validate_evaluation_result), (progress, validate_evaluation_progress)):
                variants = []
                for field, value in (("stop_before", "timeline"), ("stop_before_reached", 1),
                                     ("stage", "verify_relation"), ("qualification_complete", True)):
                    changed = deepcopy(original)
                    changed[field] = value
                    variants.append(changed)
                for field in ("stop_before", "stop_before_reached"):
                    changed = deepcopy(original)
                    del changed[field]
                    variants.append(changed)
                changed = deepcopy(original)
                changed["core"]["checkpoint"]["verified"] = False
                variants.append(changed)
                changed = deepcopy(original)
                changed["core"]["checkpoint"]["owner"] = "target"
                variants.append(changed)
                for changed in variants:
                    with self.subTest(result=original is result, changed=changed), self.assertRaises(RebuildContractError):
                        validator(changed)
            active = deepcopy(progress)
            active["status"] = active["core"]["status"] = "active"
            with self.assertRaises(RebuildContractError):
                validate_evaluation_progress(active)
            for field, value in (("phase", "derive_relation"), ("span_rows", 1), ("span_rows_total", None)):
                changed = deepcopy(progress)
                changed["core"]["qualification"][field] = value
                with self.subTest(contradictory_context=field), self.assertRaises(RebuildContractError):
                    validate_evaluation_progress(changed)
            missing = deepcopy(progress)
            missing["core"]["qualification"] = None
            with self.assertRaises(RebuildContractError):
                validate_evaluation_progress(missing)


if __name__ == "__main__":
    unittest.main()
