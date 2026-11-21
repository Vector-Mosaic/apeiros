"""Read authentic ordinary-index pages after retirement of their scientific writer.

The fixture contains two descriptors and the 20 ordered physical node rows from
one staging run of installed release 0000000000000000000000000000000000000000.
It used the v2 compressed, all-roots application generation. At cut 2 the
single root-visible Evidence was "alpha lemma". At cut 5 revision 2 replaced
it with "beta lemma". These are synthetic projections, not a Mission database.
"""

import base64
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import unittest

from research_core import owner_content_access as access
from research_core.owner_content_index import inventory_directory_key
from research_core.workspace_store import WorkspaceIntegrityError


FIXTURE = Path(__file__).parent / "fixtures" / "ordinary-index-two-revisions.json.gz"
PROJECT = "project.test"
MISSION = "mission.reader"
ROOTS = (
    "a342d9944104b011295a2cd390a1cbc1250337fcd3629fe0ea93b2ad663a77cc",
    "8866a2ae9b8b2b3beca0464bdf6f87240fe506df34389a8ddc04b0f73bd454c2",
)


class RetainedOrdinaryIndexReaderTests(unittest.TestCase):
    def setUp(self):
        blob = FIXTURE.read_bytes()
        self.assertEqual(hashlib.sha256(blob).hexdigest(),
                         "eaee1b650ced330e89c1715084e306377e6f968306c7020bb92cb546f29cd17d")
        fixture = json.loads(gzip.decompress(blob))
        self.first, self.last = fixture["descriptors"]
        self.assertEqual(tuple(d["root"]["digest"] for d in fixture["descriptors"]), ROOTS)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owner_content_index_node "
                        "(node_digest TEXT PRIMARY KEY, node_kind TEXT, node_json BLOB)")
        self.db.execute("CREATE TABLE workspace_metadata "
                        "(singleton INTEGER PRIMARY KEY, application_version TEXT)")
        self.db.execute("INSERT INTO workspace_metadata VALUES (1, ?)", (fixture["application_version"],))
        self.db.executemany("INSERT INTO owner_content_index_node VALUES (?, ?, ?)", (
            (digest, kind, base64.b64decode(node["bytes"], validate=True))
            for digest, kind, node in fixture["rows"]
        ))
        self.db.commit()

    def hits(self, descriptor, scope, text):
        reader = access._index(self.db, descriptor)
        prefix = ("lexical", PROJECT, MISSION, scope, "root", "evidence", "content")
        return [row.key[2] for row in reader.search_field(directory_prefix=prefix, query=text)]

    def test_pinned_roots_keep_their_own_current_and_retained_revisions(self):
        self.db.execute("PRAGMA query_only=ON")
        expected = (
            (self.first, "current_at_cut", [1]),
            (self.first, "retained_history", [1]),
            (self.last, "current_at_cut", [2]),
            (self.last, "retained_history", [1, 2]),
        )
        for descriptor, scope, revisions in expected:
            with self.subTest(root=descriptor["root"]["digest"], scope=scope):
                self.assertEqual(self.hits(descriptor, scope, "lemma"), revisions)
                for word, revision in (("alpha", 1), ("beta", 2)):
                    self.assertEqual(self.hits(descriptor, scope, word),
                                     [revision] if revision in revisions else [])

    def test_latest_root_recovers_exact_historical_heads_and_pagination(self):
        self.db.execute("PRAGMA query_only=ON")
        directory = inventory_directory_key(PROJECT, MISSION, "retained_history", "root", "evidence")
        reader = access._index(self.db, self.last)
        refs = []
        for revision, text in ((1, "alpha lemma"), (2, "beta lemma")):
            row = reader.posting(directory, ("evidence", "lemma", revision))
            ref = {"kind": "evidence", "identity": "lemma", "revision": revision,
                   "payload_sha256": hashlib.sha256(text.encode()).hexdigest()}
            self.assertEqual(dict(row.metadata["reference"]), ref)
            refs.append(ref)
        after = ("evidence", "lemma", 1)
        self.assertEqual([r.key for r in reader.postings(directory, after=after)],
                         [("evidence", "lemma", 2)])
        for cut, expected in ((1, []), (2, [1]), (4, [1]), (5, [2])):
            with self.subTest(cut=cut):
                self.assertEqual([ref["revision"] for ref in refs if access.source_is_current_at_cut(
                    self.db, project_id=PROJECT, mission_id=MISSION, reference=ref,
                    cut=cut, descriptor=self.last,
                )], expected)

    def test_valid_page_substituted_under_another_digest_fails_until_rollback(self):
        self.db.execute("UPDATE owner_content_index_node SET node_json = "
                        "(SELECT node_json FROM owner_content_index_node WHERE node_digest=?) "
                        "WHERE node_digest=?", ROOTS)
        with self.assertRaises(WorkspaceIntegrityError):
            self.hits(self.last, "current_at_cut", "beta")
        self.assertEqual(self.hits(self.first, "current_at_cut", "alpha"), [1])
        self.db.rollback()
        self.assertEqual(self.hits(self.last, "current_at_cut", "beta"), [2])
