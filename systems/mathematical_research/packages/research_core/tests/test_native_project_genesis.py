"""Native cut-zero construction on staging's actual SQLite extension."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from research_core import native_store, workspace_schema


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"), "requires staging's selected native library")
class NativeProjectGenesisTests(unittest.TestCase):
    def test_empty_genesis_and_retained_import_have_distinct_authenticated_cuts(self):
        def send(connection, payload):
            return json.loads(connection.execute("SELECT rhx_import(?)", (json.dumps(payload),)).fetchone()[0])

        def construct(path, project, retained=False):
            with closing(workspace_schema._connect_workspace(path)) as con:
                bridge = native_store.attach(con)
                con.execute("BEGIN IMMEDIATE")
                if retained:
                    send(con, {"action": "begin", "temporal": {
                        "project_id": project, "source_cut": 0, "target_cut": 1}})
                    desc = send(con, {"action": "temporal_finish"})
                else:
                    desc = send(con, {"action": "initialize_empty_project", "project_id": project})
                self.assertEqual(desc["generation"], 1)
                bridge.call("rhx_finalize", None, desc)
                con.commit()
            with closing(workspace_schema._connect_workspace(path)) as reopened:
                bridge = native_store.attach(reopened)
                self.assertEqual(bridge.call("rhx_read", desc, {"op": "temporal_info"}),
                                 {"enabled": True, "project_id": project, "latest_cut": int(retained)})
                reopened.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.Error):
                    send(reopened, {"action": "initialize_empty_project", "project_id": project})
                reopened.rollback()
            return desc

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = "project.birch_swinnerton_dyer"
            first = construct(root / "fresh.sqlite3", project)
            self.assertEqual(construct(root / "repeat.sqlite3", project), first)
            self.assertNotEqual(construct(root / "other.sqlite3", "project.riemann_hypothesis"), first)
            self.assertNotEqual(construct(root / "retained.sqlite3", project, retained=True), first)
            with closing(workspace_schema._connect_workspace(root / "rollback.sqlite3")) as con:
                native_store.attach(con)
                for invalid in ({"action": "initialize_empty_project", "project_id": ""},
                                {"action": "initialize_empty_project", "project_id": project, "source_cut": 0},
                                {"action": "begin", "temporal": {"project_id": project, "source_cut": 0, "target_cut": 0}}):
                    con.execute("BEGIN IMMEDIATE")
                    with self.assertRaises(sqlite3.Error):
                        send(con, invalid)
                    con.rollback()
                with self.assertRaises(sqlite3.Error):
                    send(con, {"action": "initialize_empty_project", "project_id": project})
                con.execute("BEGIN IMMEDIATE")
                self.assertEqual(send(con, {"action": "initialize_empty_project", "project_id": project}), first)
                con.rollback()
                self.assertFalse(con.execute("SELECT 1 FROM sqlite_master WHERE name GLOB 'rhx_*'").fetchone())
