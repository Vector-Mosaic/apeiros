import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from research_core import frozen_ordinary_owner_census as census
from research_core import release_native_runtime as runtime


class FrozenOwnerCensusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.owners = {"current": ["a", "b", "a"], "events": ["c", "a"]}
        self.roots = {role: {"count": len(rows), "id": i}
                      for i, (role, rows) in enumerate(self.owners.items(), 1)}
        self.reads = []
        self.normal = {"current": ["d", "e", "d", "f"], "events": ["1"]}
        self.snapshot = 27

    def read(self, request):
        role = request["role"]
        root_pin = hashlib.sha256(role.encode()).hexdigest()
        self.assertIn(request["root_sha256"], (None, root_pin))
        start, limit = request["offset"], request["limit"]
        self.reads.append((role, start, limit))
        rows = self.owners[role]
        end = min(start + limit, len(rows))
        return {"role": role, "base_cut": 12, "root_sha256": root_pin, "total_rows": len(rows),
                "offset": start, "next_offset": end, "complete": end == len(rows),
                "owner_sha256": sorted({x * 64 for x in rows[start:end]}),
                "projection_profile_digest": "d" * 64, "roots": self.roots}

    def test_interrupted_exact_coverage_and_reuse(self):
        def interrupt(_):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            census.generate(self.read, self.output, limit=2, progress=interrupt)
        self.assertFalse((self.output / census.ARTIFACT).exists())
        self.reads.clear()
        receipt = census.generate(self.read, self.output, limit=2)
        self.assertEqual(self.reads, [("current", 0, 1), ("current", 2, 2), ("events", 0, 2)])
        raw = (self.output / census.ARTIFACT).read_bytes()
        self.assertEqual(receipt["artifact_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(json.loads(raw)["owner_sha256"], [c * 64 for c in "abc"])
        self.assertEqual(receipt["row_counts"], {"current": 3, "events": 2})
        self.assertEqual(census.generate(self.read, self.output, limit=2), receipt)
        self.roots["events"]["id"] = 123
        with self.assertRaisesRegex(ValueError, "different roots"):
            census.generate(self.read, self.output, limit=2)

    def test_a_changed_pair_or_short_coverage_cannot_issue(self):
        def short(request):
            return self.read(request) | {"next_offset": 0}
        with self.assertRaisesRegex(ValueError, "ordinal extent"):
            census.generate(short, self.output, limit=2)
        def changed(request):
            r = self.read(request)
            if r["role"] == "events":
                r["roots"] = self.roots | {"current": {"count": 3, "id": 9}}
            return r
        with self.assertRaisesRegex(ValueError, "changed during census"):
            census.generate(changed, self.output, limit=2)
        self.assertFalse((self.output / "complete.json").exists())

    def test_installed_dispatch_supersedes_ambient_owner_files_and_restores_context(self):
        lib = ("/sealed/librh_index_engine_prototype.so", "b" * 64)
        sentinel = ("/outside", "0" * 64)
        selected = ("/sealed/" + runtime.FROZEN_OWNER_SET_NAME, "c" * 64)
        with patch.dict(os.environ, dict(zip(runtime._OWNER_ENV, sentinel)), clear=True):
            for pin in (selected, (None, None)):
                with patch.object(runtime, "_read_release", return_value=(lib, None, pin)):
                    with runtime._release_native_environment(self.output):
                        self.assertEqual(tuple(os.environ.get(k) for k in runtime._OWNER_ENV), pin)
                self.assertEqual(tuple(os.environ.get(k) for k in runtime._OWNER_ENV), sentinel)

    def read_both(self, request):
        if request["op"] == "audit_frozen_ordinary_owner_census":
            return self.read(request)
        self.assertEqual(request["op"], "audit_normal_ordinary_owner_census")
        role, start, limit = request["role"], request["offset"], request["limit"]
        self.reads.append((f"normal.{role}", start, limit))
        rows = self.normal[role]
        end = min(start + limit, len(rows))
        pin = hashlib.sha256(f"{role}/{self.snapshot}".encode()).hexdigest()
        self.assertIn(request["root_sha256"], (None, pin))
        # Each range touches the same top-level anchor. Later rows can
        # also contain a second, nested eligible subtree.
        anchors = [[31 if role == "current" else 37, pin]] if rows else []
        if end > 2:
            anchors.append([41, "9" * 64])
        return {"role": role, "base_cut": 12, "root_sha256": pin, "total_rows": len(rows),
                "offset": start, "next_offset": end, "complete": end == len(rows),
                "owner_sha256": sorted({x * 64 for x in rows[start:end]}),
                "projection_profile_digest": "d" * 64, "roots": self.roots,
                "snapshot_cut": self.snapshot, "anchors": anchors}

    def issue(self, *, read=None, directory=None, **kwargs):
        return census.generate(read or self.read_both, directory or self.output,
                               limit=2, include_normal=True, **kwargs)

    def test_normal_interruption_distinct_checkpoints_and_complete_v2(self):
        def interrupt(row):
            self.assertEqual((row["portion"], row["through"], row["total"]), ("normal", 2, 4))
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.issue(progress=interrupt)
        self.assertFalse((self.output / census.ARTIFACT).exists())
        with self.assertRaisesRegex(ValueError, "include-normal"):
            census.generate(self.read, self.output, limit=2)
        progress = []
        self.reads.clear()
        receipt = self.issue(progress=progress.append)
        self.assertEqual(self.reads[:3], [("normal.current", 0, 1), ("normal.current", 2, 2),
                                         ("normal.events", 0, 2)])
        self.assertEqual({r["portion"] for r in progress}, {"normal", "frozen"})
        self.assertEqual([r["reused"] for r in progress], [True, False, False, False, False, False])
        raw = (self.output / census.ARTIFACT).read_bytes()
        self.assertEqual(receipt["artifact_sha256"], hashlib.sha256(raw).hexdigest())
        asset = json.loads(raw)
        self.assertEqual(asset["schema"], "rhx.frozen-ordinary-owner-set.v2")
        self.assertEqual(asset["owner_sha256"], [c * 64 for c in "abc"])
        self.assertEqual(asset["row_counts"], {"current": 3, "events": 2})
        normal = asset["normal"]
        self.assertEqual(normal["snapshot_cut"], 27)
        self.assertEqual(normal["current"]["total_rows"], 4)
        self.assertEqual(normal["current"]["owner_sha256"], [c * 64 for c in "def"])
        self.assertEqual(normal["events"]["owner_sha256"], ["1" * 64])
        self.assertEqual(normal["current"]["anchors"], [[31, normal["current"]["root_sha256"]],
                                                       [41, "9" * 64]])
        self.assertEqual(receipt["normal"]["current"]["anchor_count"], 2)
        self.assertEqual(self.issue(), receipt)
        self.snapshot += 1
        with self.assertRaisesRegex(ValueError, "different roots or snapshot"):
            self.issue()

    def test_normal_empty_subtrees_and_different_frozen_extents(self):
        self.normal["current"] = []
        self.owners["events"] = []
        self.roots["events"] = None
        self.issue()
        asset = json.loads((self.output / census.ARTIFACT).read_bytes())
        self.assertEqual(asset["row_counts"], {"current": 3, "events": 0})
        self.assertEqual(asset["normal"]["current"]["anchors"], [])
        self.assertEqual(asset["normal"]["events"]["total_rows"], 1)

    def test_normal_checkpoint_body_and_source_are_rechecked(self):
        def interrupt(_):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.issue(progress=interrupt)
        db = sqlite3.connect(self.output / "census.sqlite3")
        self.addCleanup(db.close)
        db.execute("UPDATE ranges SET body=? WHERE role='normal.current'", (b"{}",))
        db.commit()
        with self.assertRaisesRegex(ValueError, "checkpoint digest"):
            self.issue()
        self.assertFalse((self.output / census.ARTIFACT).exists())

    def test_normal_refuses_incomplete_or_mixed_ranges_and_anchor_conflicts(self):
        for index, change in enumerate([
            {"root_sha256": "0" * 64}, {"total_rows": 5, "complete": False},
            {"next_offset": 3}, {"offset": 1}, {"snapshot_cut": 28}, {"snapshot_cut": True},
            {"projection_profile_digest": "0" * 64}, {"role": "events"},
            {"anchors": [[31, "8" * 64]]}, {"anchors": [[31, "0" * 64], [31, "0" * 64]]},
            {"anchors": [[0, "0" * 64]]}, {"anchors": [[1 << 63, "0" * 64]]},
            {"anchors": [[True, "0" * 64]]}, {"anchors": [[2, "A" * 64]]},
            {"anchors": []}, {"owner_sha256": []}, {"owner_sha256": ["1" * 64, "1" * 64]},
            {"roots": self.roots | {"events": {"id": 121, "count": 2}}},
        ]):
            with self.subTest(change=change):
                directory = self.output / str(index)
                directory.mkdir(mode=0o700)
                def altered(request):
                    page = self.read_both(request)
                    if request["offset"] and "anchors" in page:
                        page.update(change)
                    return page
                with self.assertRaises(ValueError):
                    self.issue(read=altered, directory=directory)
                self.assertFalse((directory / census.ARTIFACT).exists())

    def test_normal_roles_require_a_common_snapshot_and_disjoint_anchors(self):
        for i, change in enumerate([{"snapshot_cut": 28}, {"anchors": [[31, "3" * 64]]}]):
            directory = self.output / str(i)
            directory.mkdir(mode=0o700)
            def altered(request):
                page = self.read_both(request)
                if "anchors" in page and request["role"] == "events":
                    page.update(change)
                return page
            with self.assertRaises(ValueError):
                self.issue(read=altered, directory=directory)
            self.assertFalse((directory / "complete.json").exists())

    def sealed_fixture(self, version):
        release = self.output / f"release-{version}"
        asset = release / runtime.FROZEN_OWNER_SET_NAME
        asset.parent.mkdir(mode=0o700, parents=True)
        receipt = census.generate(self.read_both, asset.parent, limit=2, include_normal=version == 2)
        asset.chmod(0o444)
        self.reads.clear()
        return release, (str(asset), receipt["artifact_sha256"])

    def test_installed_v1_or_v2_only_supplies_matching_frozen_inventory(self):
        for version in (1, 2):
            release, pin = self.sealed_fixture(version)
            self.snapshot += 1
            directory = self.output / f"out-{version}"
            directory.mkdir(mode=0o700)
            with (patch.object(runtime, "_read_release", return_value=(None, None, pin)),
                  patch.object(runtime.native_store, "_admission_custody") as custody):
                progress = []
                self.issue(directory=directory, release=release, progress=progress.append)
                custody.assert_called_once_with(Path(pin[0]), kind="frozen census")
            self.assertEqual({role for role, _, _ in self.reads}, {"normal.current", "normal.events"})
            self.assertEqual([row["reused"] for row in progress if row["portion"] == "frozen"], [True, True])
            result = json.loads((directory / census.ARTIFACT).read_bytes())
            self.assertEqual(result["normal"]["snapshot_cut"], self.snapshot)
            self.assertEqual(result["owner_sha256"], [c * 64 for c in "abc"])

    def test_unbound_or_stale_frozen_inventory_does_not_establish_absence(self):
        release, pin = self.sealed_fixture(1)
        self.roots["events"]["id"] = 202
        self.owners["events"] = ["f", "a"]
        for i, selected in enumerate([None, (None, None, pin)]):
            directory = self.output / str(i)
            directory.mkdir(mode=0o700)
            self.reads.clear()
            with (patch.dict(os.environ, dict(zip(runtime._OWNER_ENV, pin))),
                  patch.object(runtime, "_read_release", return_value=selected),
                  patch.object(runtime.native_store, "_admission_custody")):
                self.issue(directory=directory, release=release)
            self.assertIn(("events", 0, 2), self.reads)
            result = json.loads((directory / census.ARTIFACT).read_bytes())
            self.assertEqual(result["owner_sha256"], [c * 64 for c in "abf"])

    def test_release_inventory_requires_custody_and_exact_pinned_bytes(self):
        release, pin = self.sealed_fixture(1)
        with (patch.object(runtime, "_read_release", return_value=(None, None, pin)),
              patch.object(runtime.native_store, "_admission_custody", side_effect=ValueError("custody")),
              self.assertRaisesRegex(ValueError, "custody")):
            self.issue(release=release)
        with (patch.object(runtime, "_read_release", return_value=(None, None, (pin[0], "0" * 64))),
              patch.object(runtime.native_store, "_admission_custody"),
              self.assertRaisesRegex(ValueError, "differs from its pin")):
            self.issue(release=release)
        self.assertFalse((self.output / census.ARTIFACT).exists())

    def test_malformed_pinned_supplement_cannot_issue_a_new_asset(self):
        release, (name, _) = self.sealed_fixture(2)
        path = Path(name)
        asset = json.loads(path.read_bytes())
        asset["normal"]["events"]["anchors"] = []
        raw = census.canonical_json_bytes(asset)
        path.chmod(0o600)
        path.write_bytes(raw)
        path.chmod(0o444)
        pin = (name, hashlib.sha256(raw).hexdigest())
        with (patch.object(runtime, "_read_release", return_value=(None, None, pin)),
              patch.object(runtime.native_store, "_admission_custody"),
              self.assertRaisesRegex(ValueError, "anchors")):
            self.issue(release=release)
        self.assertFalse((self.output / census.ARTIFACT).exists())

    def test_aggregate_limit_includes_the_normal_supplement(self):
        # Every single role's digests fit under this limit.
        with patch.object(census, "MAX_BYTES", 800), self.assertRaisesRegex(ValueError, "artifact limit"):
            self.issue()
        self.assertFalse((self.output / census.ARTIFACT).exists())
        self.assertFalse((self.output / "complete.json").exists())
