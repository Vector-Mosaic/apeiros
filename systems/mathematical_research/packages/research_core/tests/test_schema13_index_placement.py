"""Physical publication boundary tests; scientific witness checks share the actual installed rehearsal."""
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from research_core import native_store_profile, schema13_index_placement as placement
from research_core.workspace_store import WorkspaceIntegrityError


REQUEST = "a"*64


def populate(path):
    with closing(sqlite3.connect(path)) as db:
        schema = native_store_profile.declared_schema()
        for ddl in (*schema["main"], *schema["store"]):
            db.execute(ddl)
        db.execute("INSERT INTO rhx_rebuild_job VALUES(1,?,'{}','{}')",(REQUEST,))
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        placement.observe_empty_native_tables(db,request_sha256=REQUEST)
        placement.require_empty_native_producer(db,REQUEST)
        db.execute("INSERT INTO rhx_index_meta VALUES(1,?,5)", (b'\xf0\x00\xff',))
        db.executemany("INSERT INTO rhx_index_pages VALUES(?,?)", [(3,b'\xff\x00'), (5,b"\x00\xef")])
        db.execute("INSERT INTO rhx_index_blobs VALUES(?,?)", ("\u03b1", b'\xff\xff'))
        db.execute("INSERT INTO rhx_index_blob_refs VALUES(?,1)", ("\u03b1",))
        db.execute("UPDATE rhx_index_pages SET body=? WHERE id=3",(b"ascii",))
        db.execute("INSERT INTO rhx_index_pages VALUES(9,x'04')")
        db.execute("DELETE FROM rhx_index_pages WHERE id=9")
        db.execute("UPDATE rhx_index_pages SET id=6 WHERE id=5")
        db.execute("CREATE TABLE private_job_only(cut INTEGER)")
        db.commit()


def transfer(r,w,**kwargs):
    seal=placement.producer_inventory(r,REQUEST)
    return placement._transfer(r,w,request_sha256=REQUEST,inventory_sha256=seal["inventory_sha256"],**kwargs)


class Schema13IndexPlacementTest(unittest.TestCase):
    def test_roundtrip_existing_database_and_interrupt_before_retirement(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            donor, target = root/"source.sqlite", root/"original.sqlite"
            populate(donor)
            with closing(sqlite3.connect(target, isolation_level=None)) as w:
                w.execute("CREATE TABLE owner_content_index_node(id INTEGER)")
                w.execute("INSERT INTO owner_content_index_node VALUES(9)")
                identity = placement._identity(target)
                with placement._read_shadow(donor) as r:
                    w.execute("BEGIN IMMEDIATE")
                    def interrupt(event):
                        if event["table"] == "rhx_index_blobs" and event["phase"] == "copy":
                            raise InterruptedError("interrupted")
                    with self.assertRaises(InterruptedError):
                        transfer(r,w,progress=interrupt)
                    w.rollback()
                    self.assertEqual(w.execute("SELECT * FROM owner_content_index_node").fetchone(), (9,))
                    self.assertEqual(w.execute("SELECT count(*) FROM sqlite_schema WHERE name LIKE 'rhx_%'").fetchone(), (0,))
                    w.execute("BEGIN IMMEDIATE")
                    sizes = transfer(r,w)
                    self.assertEqual(sizes["rhx_index_pages"]["rows"], 2)
                    w.execute("DROP TABLE owner_content_index_node")
                    w.commit()
            with closing(sqlite3.connect(target)) as cold:
                self.assertEqual(placement._identity(target), identity)
                self.assertEqual(cold.execute("SELECT * FROM rhx_index_pages ORDER BY id").fetchall(),
                                 [(3,b'ascii'),(6,b'\x00\xef')])
                self.assertFalse(cold.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name IN ('owner_content_index_node','private_job_only')").fetchall())

    def test_corrupt_transfer_including_type_and_rogue_rows_aborts(self):
        with TemporaryDirectory() as tmp:
            donor = Path(tmp)/"source.sqlite"
            populate(donor)
            for breakage in ("UPDATE rhx_index_pages SET body=X'BEEF' WHERE id=3",
                             "UPDATE rhx_index_pages SET body=CAST(body AS TEXT) WHERE id=3",
                             "INSERT INTO rhx_index_pages VALUES(7, X'AC')"):
                with self.subTest(breakage=breakage), placement._read_shadow(donor) as r, closing(sqlite3.connect(":memory:")) as w:
                    def corrupt(event):
                        if event["phase"] == "copy" and event["table"] == "rhx_index_pages":
                            w.execute(breakage)
                    w.execute("BEGIN")
                    with self.assertRaisesRegex(WorkspaceIntegrityError, "transferred"):
                        transfer(r,w,progress=corrupt)
                    w.rollback()
                    self.assertEqual(w.execute("SELECT count(*) FROM sqlite_schema").fetchone(),(0,))

    def test_preexisting_donor_corruption_and_missing_tombstones_fail_before_retirement(self):
        for statement in (
            "UPDATE rhx_index_pages SET body=x'43' WHERE id=6",
            "DELETE FROM rhx_index_blobs",
            "INSERT INTO rhx_index_blob_refs VALUES('orphan',1)",
            "DELETE FROM born13_native_producer_event WHERE seq=1",
        ):
            with self.subTest(statement=statement), TemporaryDirectory() as tmp:
                donor=Path(tmp)/"shadow.sqlite"
                populate(donor)
                # Independent connection has no native-producer TEMP triggers.
                with closing(sqlite3.connect(donor)) as damage:
                    damage.execute(statement)
                    damage.commit()
                with placement._read_shadow(donor) as r, closing(sqlite3.connect(":memory:")) as w:
                    w.execute("CREATE TABLE owner_content_index_node(body)")
                    w.execute("BEGIN")
                    with self.assertRaisesRegex(WorkspaceIntegrityError,"producer"):
                        transfer(r,w)
                    w.rollback()
                    self.assertIsNotNone(w.execute("SELECT 1 FROM sqlite_schema WHERE name='owner_content_index_node'").fetchone())

    def test_committed_output_only_survives_writer_reopen_and_untracked_legacy_refused(self):
        with TemporaryDirectory() as tmp:
            donor=Path(tmp)/"shadow.sqlite"
            populate(donor)
            with closing(sqlite3.connect(donor,isolation_level=None)) as w:
                before=placement.producer_inventory(w,REQUEST)
                placement.observe_native_writes(w,request_sha256=REQUEST,initialize=False)
                w.execute("BEGIN")
                w.execute("INSERT OR REPLACE INTO rhx_index_pages VALUES(6,x'11')")
                self.assertNotEqual(before,placement.producer_inventory(w,REQUEST))
                w.rollback()
                self.assertEqual(before,placement.producer_inventory(w,REQUEST))
                w.execute("INSERT OR REPLACE INTO rhx_index_pages VALUES(6,x'22')")
            with placement._read_shadow(donor) as r, closing(sqlite3.connect(":memory:")) as w:
                w.execute("BEGIN")
                transfer(r,w)
                self.assertEqual(w.execute("SELECT body FROM rhx_index_pages WHERE id=6").fetchone()[0],b'\x22')
            with closing(sqlite3.connect(donor,isolation_level=None)) as w:
                w.execute("DROP TABLE born13_native_producer_seal")
                with self.assertRaisesRegex(WorkspaceIntegrityError,"lacks its origin"):
                    placement.observe_native_writes(w,request_sha256=REQUEST)
                w.execute("DROP TABLE born13_native_producer_event")
                w.execute("BEGIN IMMEDIATE")
                with self.assertRaisesRegex(WorkspaceIntegrityError,"retroactively"):
                    placement.observe_empty_native_tables(w,request_sha256=REQUEST)
                self.assertTrue(w.in_transaction)
                w.rollback()

    def test_empty_origin_enrollment_uses_native_ddl_and_is_atomic_with_first_write(self):
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
            ddl = native_store_profile.declared_schema()
            db.execute(ddl["store"][0])
            db.execute("INSERT INTO rhx_rebuild_job VALUES(1,?, '{}','{}')",(REQUEST,))
            with self.assertRaisesRegex(WorkspaceIntegrityError,"import transaction"):
                placement.observe_empty_native_tables(db,request_sha256=REQUEST)
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(WorkspaceIntegrityError,"schema differs"):
                placement.observe_empty_native_tables(db,request_sha256=REQUEST)
            db.rollback()
            for trial in ("rollback","commit"):
                db.execute("BEGIN IMMEDIATE")
                for definition in ddl["main"]:
                    db.execute(definition)
                placement.observe_empty_native_tables(db,request_sha256=REQUEST)
                self.assertTrue(db.in_transaction)
                placement.require_empty_native_producer(db,REQUEST)
                with self.assertRaisesRegex(WorkspaceIntegrityError,"already enrolled"):
                    placement.observe_empty_native_tables(db,request_sha256=REQUEST)
                db.execute("INSERT INTO rhx_index_meta VALUES(1,x'3249',3)")
                self.assertEqual(placement.producer_inventory(db, REQUEST)["events"],1)
                if trial=="rollback":
                    db.rollback()
                    self.assertEqual(db.execute("SELECT name FROM main.sqlite_schema").fetchall(),[("rhx_rebuild_job",)])
                    self.assertFalse(db.execute("SELECT name FROM temp.sqlite_schema WHERE type='trigger'").fetchall())
                else:
                    db.commit()
                    self.assertEqual(placement.producer_inventory(db, REQUEST)["events"],1)


    def test_refuses_donor_ddl_before_target_mutation(self):
        with TemporaryDirectory() as tmp:
            donor = Path(tmp)/"source.sqlite"
            populate(donor)
            with closing(sqlite3.connect(donor)) as w:
                w.execute("ALTER TABLE rhx_index_pages ADD COLUMN substituted BLOB")
                w.commit()
            with self.assertRaisesRegex(WorkspaceIntegrityError, "schema differs"):
                placement.inspect_transfer(donor)


if __name__ == "__main__":
    unittest.main()
