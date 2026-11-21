from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core.owner_content_access import SourceProjection
from research_core.owner_content_index import OwnerContentIndex
from research_core.owner_content_projection import PROFILE_SHA256, PROJECTION_FIELDS
from research_core.owner_content_storage import (
    decode_page_bytes, encode_page_bytes, frame_page_lifetime, page_reference_count,
)
from research_core.workspace_schema import (
    APPLICATION_VERSION, PREVIOUS_MISSION_RUNTIME_APPLICATION_VERSION,
    owner_content_compressed_storage, owner_content_current_root_storage,
)


class OwnerContentLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.execute("CREATE TABLE owner_content_index_node (node_digest TEXT PRIMARY KEY,node_kind TEXT,node_json TEXT)")

    def _source(self, revision=1, content="lemma alpha", identity="context.lifetime"):
        fields = {name: {field: content if field == "content" else identity if field == "id" else ""
                        for field in PROJECTION_FIELDS[name]["context"]}
                  for name in ("root", "delegated")}
        digest = hashlib.sha256(f"{identity}/{revision}/{content}".encode()).hexdigest()
        return SourceProjection("project.rh", "mission.lifetime", "context", identity,
                                revision, digest, revision, {}, fields, selected_at_commit=revision)

    def _index(self, descriptor=None, *, live=False):
        return OwnerContentIndex(self.connection, PROFILE_SHA256, descriptor,
                                 compressed_storage=True, current_root_storage=live)

    def _bootstrap(self, source, *, live=False):
        self.connection.execute("BEGIN")
        descriptor = self._index(live=live).bootstrap((("retained_history", source), ("current_at_cut", source)))
        self.connection.commit()
        return descriptor

    def _rows(self):
        return dict((digest, (kind, stored)) for digest, kind, stored in self.connection.execute(
            "SELECT node_digest,node_kind,node_json FROM owner_content_index_node"))

    def _assert_counts(self, descriptor):
        index = self._index(descriptor, live=True)
        expected, visited, pending = Counter({descriptor["root"]["digest"]: 1}), set(), [descriptor["root"]["digest"]]
        with index.operation():
            while pending:
                digest = pending.pop()
                if digest in visited:
                    continue
                visited.add(digest)
                kind, stored = index._engine.packed._lifetime_row(digest)
                references = index._engine._object_references(digest, kind)
                expected.update(references)
                pending.extend(references)
        rows = self._rows()
        self.assertEqual(set(rows), visited)
        self.assertEqual({digest: page_reference_count(stored) for digest, (_kind, stored) in rows.items()}, dict(expected))
        return expected

    def _convert(self, descriptor):
        self.connection.execute("BEGIN")
        report = self._index(descriptor).initialize_current_root_storage()
        self.connection.commit()
        return report

    def test_lifetime_frame_preserves_bytes_and_rejects_invalid_frames(self):
        for raw in (b'{"a":1}', json.dumps({"text": "qualified " * 1000}).encode()):
            for compressed in (False, True):
                stored = encode_page_bytes(raw, compressed=compressed)
                framed = frame_page_lifetime(stored, 3)
                self.assertEqual(decode_page_bytes(framed), raw)
                self.assertEqual(page_reference_count(framed), 3)
                changed = frame_page_lifetime(framed, 7)
                self.assertEqual(changed[16:], framed[16:])
                self.assertEqual(decode_page_bytes(changed), raw)
                self.assertEqual(page_reference_count(changed), 7)
        for invalid in (b"VMRHOCI\x02", b"VMRHOCI\x02" + b"\0" * 8 + b"\x07garbage"):
            with self.assertRaises(ValueError):
                decode_page_bytes(invalid)
        self.assertTrue(owner_content_compressed_storage(PREVIOUS_MISSION_RUNTIME_APPLICATION_VERSION))
        self.assertFalse(owner_content_current_root_storage(PREVIOUS_MISSION_RUNTIME_APPLICATION_VERSION))
        self.assertTrue(owner_content_current_root_storage(APPLICATION_VERSION))

    def test_initial_prune_preserves_logical_history_and_shared_objects(self):
        latest = self._bootstrap(self._source())
        unused = "f" * 64
        self.connection.execute("INSERT INTO owner_content_index_node VALUES (?, 'range-source', '{}')", (unused,))
        self.connection.commit()
        self.assertIn(unused, self._rows())
        before = tuple(self._index(latest).iter_entries())
        before_count = len(self._rows())
        report = self._convert(latest)
        self.assertGreater(report["deleted_nodes"], 0)
        self.assertEqual(report["retained_nodes"] + report["deleted_nodes"], before_count)
        self.assertNotIn(unused, self._rows())
        self.assertEqual(tuple(self._index(latest, live=True).iter_entries()), before)
        self.assertGreater(max(self._assert_counts(latest).values()), 1)

    def test_failed_initialization_rolls_back_without_partial_deletion(self):
        latest = self._bootstrap(self._source())
        unused = "f" * 64
        self.connection.execute("INSERT INTO owner_content_index_node VALUES (?, 'range-source', '{}')", (unused,))
        self.connection.commit()
        before = self._rows()
        index = self._index(latest)
        self.connection.execute("BEGIN")
        original = index._engine.packed._lifetime_row
        seen = 0
        def fail(digest):
            nonlocal seen
            seen += 1
            if seen == 3:
                raise RuntimeError("injected lifetime failure")
            return original(digest)
        with patch.object(index._engine.packed, "_lifetime_row", side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                index.initialize_current_root_storage()
        self.connection.rollback()
        self.assertEqual(self._rows(), before)


if __name__ == "__main__":
    unittest.main()
