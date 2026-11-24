import hashlib
import json
import os
from pathlib import Path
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
