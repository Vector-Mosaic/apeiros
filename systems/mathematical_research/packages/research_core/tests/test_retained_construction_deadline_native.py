"""Loaded native Close rollback/floor recovery; execute only on RH staging.

The finite fixture reaches its cursor through genuine dictionary and interval
construction. Controlled outer SQL exhaustion is not a reproduction of the
production inner statement, a native latency bound, or corpus-scale evidence.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_core.native_store import attach
from research_core.native_store_profile import declared_schema
from research_core.owner_content_index import _tuple_sort_key
from research_core.retained_rebuild_construction import ConstructionStage
from research_core.retained_rebuild_contract import request_digest
from research_core.retained_rebuild_job import RetainedJob, StopControl
from research_core.retained_rebuild_native import NativeConstruction
from research_core.workspace_schema import _connect_workspace
from test_retained_rebuild_job import request_fixture


_SCOPE = b"deadline-close"
_ONE = {"max_units": 1, "max_millis": 1000, "max_output_bytes": 16 << 20}


def _native_snapshot(connection):
    """Exact tiny-fixture state, never a retained research database readback."""
    def rows(statement, parameters=()):
        # Workspace connections use sqlite3.Row. Compare stored values across
        # proxies and cold reopens, independently of each connection's factory.
        return [tuple(row) for row in connection.execute(statement, parameters)]

    return {
        "pages": rows("SELECT id,body FROM rhx_index_pages ORDER BY id"),
        "work": rows("SELECT key,value FROM rhx_bulk_work WHERE scope=? ORDER BY key", (_SCOPE,)),
        "cursor": rows("SELECT binding,state FROM rhx_bulk_cursor WHERE scope=?", (_SCOPE,)),
        "output": rows("SELECT seq,stream,key,value FROM rhx_bulk_output WHERE scope=? ORDER BY seq", (_SCOPE,)),
        "streams": rows(
            "SELECT stream,input_closed,output_closed FROM rhx_bulk_streams WHERE scope=? ORDER BY stream",
            (_SCOPE,)),
        "allocation": rows("SELECT singleton,next_page FROM rhx_bulk_allocation ORDER BY singleton"),
    }


class _ExpireAfterNative:
    """Preserve the real owner's handler, transaction and connection identity."""

    def __init__(self, connection, clock):
        self.connection, self.clock = connection, clock
        self.armed = False
        self.completed_native = []
        self.interrupt_codes = []
        connection.create_function("test_expire_after_native", 1, self._expire)

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def _expire(self, payload):
        # SQLite evaluates the argument first: the real native page/work/cursor
        # mutation has returned before we exhaust the enclosing owner deadline.
        self.completed_native.append(json.loads(payload))
        self.clock[0] += 2.0
        return payload

    def execute(self, statement, parameters=()):
        if self.armed and statement == "SELECT rhx_bulk_construct(?)":
            self.armed = False
            statement = """WITH RECURSIVE spin(n,payload) AS (
                SELECT 0,test_expire_after_native(rhx_bulk_construct(?))
                UNION ALL SELECT n+1,payload FROM spin WHERE n<20000
            ) SELECT payload FROM spin ORDER BY n DESC LIMIT 1"""
            try:
                return self.connection.execute(statement, parameters)
            except sqlite3.OperationalError as error:
                self.interrupt_codes.append(error.sqlite_errorcode)
                raise
        return self.connection.execute(statement, parameters)


class RetainedConstructionDeadlineNativeTests(unittest.TestCase):
    def _reach_close_emission(self, connection, binding):
        """Return a real pre-emission cursor and its rolled-back one-step oracle."""
        native = NativeConstruction(connection)
        connection.execute("BEGIN IMMEDIATE")
        for statement in declared_schema()["main"]:
            connection.execute(statement)
        native.construct({"action": "prepare", "first_page": 1})

        def ordinary(name, entries):
            scope = name.encode("ascii")
            connection.executemany("INSERT INTO rhx_bulk_work VALUES(?,?,?)", [
                (scope, b"input/" + key, json.dumps([list(key), list(value)], separators=(",", ":")).encode())
                for key, value in sorted(entries)])
            connection.execute("INSERT INTO rhx_bulk_streams(scope,stream,input_closed) VALUES(?,?,1)",
                               (scope, b"input/"))
            control = {"scope": list(scope), "binding": binding}
            native.construct({**control, "action": "initialize", "initialization": {
                "kind": "ordinary", "input_prefix": list(b"input/"), "output_prefix": list(b"out")}})
            for _ in range(100):
                progress = native.construct({**control, "action": "step", "budget": _ONE})["state"]
                self.assertEqual(progress["level"], 0)
                # Only this finite dictionary's terminal transport is consumed;
                # its actual native root/page bodies remain in the fixture.
                connection.execute("DELETE FROM rhx_bulk_output WHERE scope=?", (scope,))
                if progress["complete"]:
                    self.assertEqual(progress["root"]["count"], len(entries))
                    return progress["root"]
            self.fail("finite dictionary construction did not finish")

        owners = [_tuple_sort_key((f"context.{number:02}",)) for number in range(1, 17)]
        digests = [hashlib.sha256(b"rhx.temporal.owner-key.v1\0" + owner).digest() for owner in owners]
        ids = [number.to_bytes(8, "big") for number in range(1, 17)]
        term = _tuple_sort_key(("lexical", "project.literal", "mission.literal", "root", "context", "content", "x"))
        term_id = (1).to_bytes(8, "big")
        context = {"compact": {"profile": "rhx-temporal-compact-v2",
            "owners": {"by_digest": ordinary("owner-digest", list(zip(digests, ids))),
                       "by_id": ordinary("owner-id", list(zip(ids, digests))), "next_id": 17},
            "targets": {"by_digest": None, "by_id": None, "next_id": 2},
            "terms_by_id": ordinary("term-id", [(term_id, term)])},
            "owner_keys": ordinary("owner-full", list(zip(digests, owners))),
            "terms": ordinary("term-key", [(term, term_id)]), "targets": None}
        control = {"scope": list(_SCOPE), "binding": binding}
        native.construct({**control, "action": "initialize", "initialization": {
            "kind": "temporal", "context": context, "config": {"leaf_q": 2, "branch_q": 2}, "latest_cut": 1}})
        native.construct({**control, "action": "intervals", "finished": True,
            "max_output_bytes": _ONE["max_output_bytes"], "rows": [
                {"key": {"term": 1, "owner": number}, "born": 0,
                 "end": 1 if number <= 8 else (1 << 64) - 1, "value": 1}
                for number in range(1, 17)]})
        events = connection.execute(
            "SELECT key,value FROM rhx_bulk_output WHERE scope=? AND stream=? ORDER BY key", (_SCOPE, b"E\0")).fetchall()
        self.assertEqual(len(events), 24)
        self.assertEqual(connection.execute(
            "SELECT output_closed FROM rhx_bulk_streams WHERE scope=? AND stream=?", (_SCOPE, b"E\0")).fetchone()[0], 1)
        connection.executemany("INSERT INTO rhx_bulk_work VALUES(?,?,?)",
                               [(_SCOPE, b"E\0" + key, value) for key, value in events])
        connection.execute("UPDATE rhx_bulk_streams SET input_closed=1 WHERE scope=? AND stream=?", (_SCOPE, b"E\0"))
        connection.execute("DELETE FROM rhx_bulk_output WHERE scope=? AND stream=?", (_SCOPE, b"E\0"))
        connection.execute("COMMIT")

        for _ in range(500):
            connection.execute("BEGIN IMMEDIATE")
            before = native.construct({**control, "action": "inspect"})
            after = native.construct({**control, "action": "step", "budget": _ONE})["state"]
            if before["phase"] == "Close" and after["pages"] == before["pages"] + 1:
                expected = _native_snapshot(connection)
                connection.execute("ROLLBACK")
                return before, after, expected
            connection.execute("COMMIT")
        self.fail("finite genuine intervals did not reach Close page emission")

    def test_owned_deadline_after_native_page_write_recovers_one_step_and_cold_reopens(self):
        with tempfile.TemporaryDirectory(prefix="rh-native-deadline-") as temporary:
            root = Path(temporary)
            database = root / "workspace.sqlite3"
            raw = _connect_workspace(database)
            try:
                attach(raw)  # Missing or mismatched admitted library fails, not skips.
                request = request_fixture()
                request["source"]["project_commit"] = 1
                request["resources"]["unit_target_ms"] = 1000
                binding = list(bytes.fromhex(request_digest(request)))
                before, expected_progress, expected_native = self._reach_close_emission(raw, binding)
                baseline_native = _native_snapshot(raw)
                self.assertGreater(len(expected_native["pages"]), len(baseline_native["pages"]))
                self.assertGreater(len(expected_native["output"]), len(baseline_native["output"]))

                raw.execute("BEGIN IMMEDIATE")
                RetainedJob.initialize(raw, request)
                raw.execute("COMMIT")
                clock, invalidations, admissions = [0.0], [], []
                connection = _ExpireAfterNative(raw, clock)
                stop = StopControl()
                job = RetainedJob(connection, request, job_root=root, attempt_id="a" * 32,
                                  action="build", stop=stop)
                stage = object.__new__(ConstructionStage)
                stage.job, stage.connection = job, connection
                stage.native = NativeConstruction(connection)
                stage.closure_sha256 = "f" * 64
                stage.field_count, stage.source_count = 1, 1
                stage.horizon, stage.target_cut = 1, 2
                stage.frozen = SimpleNamespace(validate_open=lambda: None)
                stage.layout = SimpleNamespace(require_disk_headroom=lambda _request: None)

                def invalidate_files():
                    invalidations.append("files")
                    self.assertFalse(raw.in_transaction)
                    self.assertTrue(job.checkpoint_verified)
                    self.assertEqual(_native_snapshot(raw), baseline_native)

                stage.files = SimpleNamespace(max_segment_bytes=16 << 20, invalidate_residency=invalidate_files)
                actual_control = stage.native.control

                def control(value):
                    invalidations.append(copy.deepcopy(value))
                    return actual_control(value)  # Exercise real native cache invalidation.

                stage.native.control = control
                assembly = stage._initial()
                assembly.update(phase="temporal_pages", active={
                    "kind": "construct", "scope": _SCOPE.hex(), "progress": before,
                    "complete": False, "needed": None, "inputs": {}, "leaf_complete": True,
                    "readback_input": None})
                job.run_unit(lambda _connection, _budget: {**job.state, "phase": "temporal_build",
                    "unit": "closure_rows", "components": {"assembly": assembly}})
                checkpoint = copy.deepcopy(job.checkpoint())
                original_assembly = copy.deepcopy(job.state["components"]["assembly"])

                def advance(state, bounds):
                    budget = stage._budget(bounds)
                    admissions.append(dict(budget))
                    if len(admissions) == 2:
                        self.assertEqual(state, original_assembly)
                        self.assertEqual(job.checkpoint(), checkpoint)
                        self.assertEqual(_native_snapshot(raw), baseline_native)
                        self.assertEqual(invalidations, ["files", {"action": "discard_assembly"}])
                        self.assertEqual((budget["max_units"], budget["max_millis"]), (1, 1))
                        self.assertEqual(budget["max_output_bytes"], admissions[0]["max_output_bytes"])
                    report = stage.native.construct({"action": "step", "scope": list(_SCOPE),
                                                     "binding": binding, "budget": budget})
                    state["active"].update(progress=report["state"], needed=report["input_needed"],
                                           complete=report["step"]["completed"])
                    state["work_units"] += report["step"]["units"]

                connection.armed = True
                with patch.object(stage, "_advance", side_effect=advance), \
                        patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
                    self.assertFalse(stage.step())

                self.assertEqual(connection.interrupt_codes, [sqlite3.SQLITE_INTERRUPT])
                self.assertEqual(len(connection.completed_native), 1)
                self.assertGreater(connection.completed_native[0]["state"]["pages"], before["pages"])
                self.assertEqual(len(admissions), 2)
                self.assertGreater(admissions[0]["max_units"], 1)
                self.assertFalse(stop.requested)
                self.assertFalse(raw.in_transaction)
                self.assertTrue(job.checkpoint_verified)
                self.assertTrue(job.diagnostics_complete)
                self.assertEqual(job.state["sequence"], checkpoint["sequence"] + 1)
                self.assertEqual(job.state["completed_units"], 1)
                self.assertEqual(job.state["components"]["assembly"]["active"]["progress"], expected_progress)
                self.assertEqual(_native_snapshot(raw), expected_native)
                durable_state = copy.deepcopy(job.state)
                raw.close()
                raw = _connect_workspace(database)
                attach(raw)
                reopened = RetainedJob(raw, request, job_root=root, attempt_id="b" * 32,
                                      action="resume", stop=StopControl())
                self.assertEqual(reopened.state, durable_state)
                self.assertFalse(reopened.state["built"])
                self.assertFalse(reopened.state["sealed"])
                self.assertEqual(_native_snapshot(raw), expected_native)
                raw.execute("BEGIN")
                observed = NativeConstruction(raw).construct({"action": "inspect", "scope": list(_SCOPE),
                                                              "binding": binding})
                raw.execute("COMMIT")
                self.assertEqual(observed, expected_progress)
            finally:
                raw.close()
            # Only this tiny synthetic fixture is disposed; no retained build,
            # scientific source, or expensive result recovery is touched.


if __name__ == "__main__":
    unittest.main()
