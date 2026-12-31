"""Exercise the same collaboration helpers from source or an installed kit."""

import json
import os
from pathlib import Path
import re
import sys
import unittest
from copy import deepcopy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engineering import assistance as aid


class Assistance(unittest.TestCase):
    def test_guide_uses_selected_kit_and_explicit_request(self):
        self.assertEqual(Path(aid.__file__).resolve(), ROOT / "engineering/assistance.py")
        guide = (ROOT / "engineering/assistance.md").read_text()
        brief, pack, restore, discovery, recent = [
            json.loads(block) for block in re.findall(r"^```json\n(.*?)^```$", guide, re.M | re.S)
        ]
        spawn = aid.request(**brief)
        self.assertIn(brief["question"], spawn["message"])
        self.assertIn("depth 1", spawn["message"])
        self.assertIn("Do not delegate further.", spawn["message"])
        self.assertEqual(spawn["task_name"], "local_sieve")
        self.assertEqual(spawn["fork_turns"], "all")
        self.assertEqual(aid.request(**dict(brief, fork_turns="none"))["fork_turns"], "none")
        for key, value in [("task_name", "../shadow"), ("fork_turns", "automatic"), ("question", " ")]:
            with self.assertRaises(ValueError):
                aid.request(**dict(brief, **{key: value}))
        self.assertEqual(pack["operation"], "pack_files")
        self.assertEqual(restore["operation"], "unpack_files")
        self.assertEqual(discovery["selection"]["mode"], "discover")
        self.assertNotIn("corpora", discovery["selection"])
        self.assertEqual(recent["selection"]["kinds"], ["evidence"])

    def test_different_domains_same_count_missing_case_and_broken_witness(self):
        # Both windows contain one multiple of 3. Equal counts alone hide the shift.
        def multiples(lo, hi):
            hits = [i for i in range(lo, hi) if i % 3 == 0]
            return dict(interval=[lo, hi], count=len(hits), witnesses=hits)

        ref = multiples(2, 5)
        fresh = dict(witnesses=[3], count=1, interval=[2, 5])
        rows = {"shifted": multiples(3, 6), "replay": fresh, "missing": dict(count=1),
                "wrong": dict(fresh, witnesses=[4]), "coerced": dict(fresh, count=True)}
        comparison = aid.compare(ref, rows)
        self.assertFalse(comparison["agree"])
        self.assertEqual(comparison["differences"], {
            "shifted": ["interval"], "missing": ["interval", "witnesses"],
            "wrong": ["witnesses"], "coerced": ["count"],
        })
        self.assertEqual(comparison["compared"], list(rows))
        self.assertTrue(aid.compare(ref, {"replay": fresh})["agree"])
        self.assertFalse(aid.compare(ref, {"extra": dict(fresh, new=1)})["agree"])

    def test_large_integers_and_deliberately_different_costs(self):
        expected = dict(weight=10**120, denominator="1987", elapsed=1.25)
        other = dict(expected, elapsed=15.75)
        fields = ["weight", "denominator"]
        self.assertTrue(aid.compare(expected, {"second": other}, fields=fields)["agree"])
        other["weight"] += 1
        self.assertEqual(aid.compare(expected, {"second": other}, fields=fields)["differences"],
                         {"second": ["weight"]})
        with self.assertRaises(ValueError):
            aid.compare(expected, {"second": other})
        for bad in ([], ["unknown"], ["weight", "weight"], "weight"):
            with self.assertRaises(ValueError):
                aid.compare(expected, {"second": other}, fields=bad)
        with self.assertRaises(ValueError):
            aid.compare({"count": 1}, {})

    @staticmethod
    def packed():
        capture_id = "raw-capture:" + "b" * 48
        files = [dict(path=path, byte_length=4, sha256=str(i)*64,
                      artifact_handle=f"capture-artifact:{capture_id}#{i}")
                 for i, path in enumerate(("x/ref.py", "timing", "x/return.json"))]
        return dict(operation="pack_files", status="packed", capture_handle="capture:" + capture_id,
                    files=files)

    def test_file_scope_selection_preserves_ordinal_and_extent(self):
        pack = self.packed()
        options = dict(complete={"x/ref.py": "The full reference."},
                       partial={"x/return.json": "The count on [2,5)."},
                       expected={"x/ref.py": "0"*64})
        expected = [
            dict(captured_material_id=pack["capture_handle"], artifact_ordinal=0,
                 exact_scope="The full reference.", coverage="complete_artifact"),
            dict(captured_material_id=pack["capture_handle"], artifact_ordinal=2,
                 exact_scope="The count on [2,5).", coverage="partial_artifact"),
        ]
        self.assertEqual(aid.scopes(pack, **options), expected)
        restored = dict(pack, operation="unpack_files", status="unpacked", destination="copy",
                        workspace_status="present_verified")
        self.assertEqual(aid.scopes(restored, **options), expected)
        manifest = aid.packed_files(restored, expected=options["expected"])
        self.assertEqual(manifest, pack["files"])
        manifest[0]["path"] = "changed"
        self.assertEqual(pack["files"][0]["path"], "x/ref.py")
        for key, value in (("partial", {"x/ref.py": "Repeated."}),
                           ("complete", {"absent": "Missing."}),
                           ("expected", {"x/ref.py": "1"*64})):
            with self.assertRaises(ValueError):
                aid.scopes(pack, **dict(options, **{key: value}))
        with self.assertRaises(ValueError):
            aid.scopes(pack)
        with self.assertRaises(ValueError):
            aid.packed_files(pack, expected={"missing": "0"*64})

    def test_wrong_capture_or_corrupt_receipt(self):
        pack = self.packed()
        cases = [dict(pack, status="rejected"), dict(pack, capture_handle="capture:bad"),
                 dict(pack, files=list(reversed(pack["files"]))), dict(pack, files=[]),
                 dict(pack, operation="unpack_files", status="unpacked")]
        for key, value in [("artifact_handle", "capture-artifact:raw-capture:" + "a"*48 + "#2"),
                           ("path", "x/ref.py"), ("path", "x"), ("path", "/tmp/method"),
                           ("path", "x/../ref.py"), ("path", ".git/x"), ("path", "x\\f"),
                           ("byte_length", True), ("sha256", "changed")]:
            item = deepcopy(pack)
            item["files"][2][key] = value
            cases.append(item)
        for case in cases:
            with self.assertRaises(ValueError):
                aid.scopes(case, complete={"x/ref.py": "Reference."})

    def test_filing_to_direct_message_and_same_revision_read(self):
        identity = "evidence:checked-period"
        args = dict(evidence_id=identity, target=dict(kind="participant", id="p.reuse"),
                    body="Includes zero. Count survives the final short block.", operation_id="transfer-1")
        record = dict(record_id=identity, revision=7)
        saved = dict(status="completed", result=dict(records=[dict(record_id="context:x", revision=3), record]))
        notice = aid.handoff(saved, **args)
        self.assertEqual(notice["references"], [dict(id=identity, revision=7)])
        self.assertEqual(notice["operation"], "send")
        self.assertEqual(notice["operation_id"], "transfer-1")
        self.assertEqual(notice["body"], args["body"])
        self.assertEqual(notice["attention"], "normal")
        next_holder = dict(kind="responsibility", id="work-shared")
        self.assertEqual(aid.handoff(saved, **dict(args, target=next_holder, attention="next_input"))["target"],
                         next_holder)
        record["revision"] = 8
        self.assertEqual(aid.revisit(notice["references"][0], "Read the source."), {
            "mode": "retrieve", "selection": dict(mode="read", purpose="Read the source.", ids=[identity+"@7"])})
        query = "How can two repeating filters share an incomplete final block?"
        selected = aid.revisit(notice["references"][0], "Compare methods.", query=query)["selection"]
        self.assertEqual(selected, dict(mode="compare", ids=[identity+"@7"],
                                        purpose="Compare methods.", queries=[dict(query=query)]))

    def test_no_guess_for_an_ambiguous_save(self):
        record = dict(record_id="evidence:source", revision=1)
        args = dict(evidence_id=record["record_id"], target=dict(kind="participant", id="p.reuse"),
                    body="Preserve both limits.", operation_id="stable")
        for records in ([], [record, record], [dict(record, record_id="evidence:other")],
                        [dict(record, revision=True)], [dict(record, revision=0)], [dict(record, revision=2**53)]):
            with self.assertRaises(ValueError):
                aid.handoff(dict(status="completed", result=dict(records=records)), **args)
        saved = dict(status="completed", result=dict(records=[record]))
        with self.assertRaises(ValueError):
            aid.handoff(dict(saved, status="pending"), **args)
        with self.assertRaises(ValueError):
            aid.handoff(saved, **args, attention="report")
        with self.assertRaises(ValueError):
            aid.handoff(saved, **dict(args, target=dict(kind="everyone", id="*")))
        with self.assertRaises(ValueError):
            aid.revisit({"id": "evidence:x@1", "revision": 2}, "Inspect.")


if __name__ == "__main__":
    unittest.main()
