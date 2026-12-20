"""Check what an uninstalled user actually sees."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import assess

ENTRY = Path(__file__).resolve().with_name("calculate.py")


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()

    def invoke(self, *args, code=0, payload=None):
        result = subprocess.run([sys.executable, "-IB", ENTRY, *args], cwd=self.root,
                                input=payload, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return json.loads(result.stderr if code else result.stdout)

    def test_usage_and_assessment(self):
        usage = self.invoke("usage")
        self.assertEqual(usage["package"]["packageId"], "apeiros-local-range")
        measured = self.invoke("assess", payload=json.dumps(usage["assessmentExample"]))
        self.assertEqual(measured["sequentialMeasuredPhasesSeconds"], 200)
        self.assertIn("error", self.invoke("assess", payload="{}", code=1))

    def test_foreign_volume_is_unknown(self):
        now = datetime.now(timezone.utc).isoformat()
        observed = dict(state="observed", sampledAt=now, volume="other", physicalAvailableBytes=20)
        for selected in (None, "", "here"):
            snapshot = dict(selectedVolume=selected, physical=observed, workspaceAvailableBytes=500)
            self.assertEqual(assess.storage(snapshot, 30)["comparison"], "unknown")

    def test_verify_on_reopen_rejects_changes(self):
        summary = self.invoke("forms", "--receipt", "r.json")
        original = self.invoke("verify", "--receipt", "r.json")
        self.assertEqual(original, dict(discriminant=-23, shards=2, forms=[[1, 1, 6], [2, -1, 3], [2, 1, 3]]))
        self.invoke("forms", "--receipt", "r.json", code=1)
        self.invoke("forms", "--resume", "r.json", "--receipt", "q.json", code=1)
        self.assertFalse((self.root / "q.json").exists())
        data = json.loads((self.root / "r.json").read_bytes())
        data["parameters"]["options"]["discriminant"] = -20
        (self.root / "other.json").write_text(json.dumps(data))
        self.invoke("verify", "--receipt", "other.json", code=1)
        file = Path(summary["files"][0]["path"])
        file.write_bytes(file.read_bytes()[:-1])
        self.invoke("verify", "--receipt", "r.json", code=1)

    def test_empty_or_invalid_domains_fail(self):
        for flag, value in (("discriminant", "0"), ("discriminant", "-1"), ("span", "0")):
            self.invoke("forms", "--receipt", "r.json", "--"+flag, value, code=1)
            self.assertFalse((self.root / "r.json").exists())
