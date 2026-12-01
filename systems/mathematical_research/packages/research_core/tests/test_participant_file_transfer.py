"""Exercise shared-file custody on the same native BSD Store as normal research."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest

import test_current_intermediate_admission as admission
from research_core.mission_evidence import read_raw_capture
from research_core.workspace_store import StaleCommandError


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the staging-admitted native Store")
class ParticipantFileTransferTests(unittest.TestCase):
    def setUp(self):
        self.fixture = admission.BSDIntermediateAdmissionTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.api = self.fixture.interface
        self.h = self.fixture.h
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sender = Path(folder.name) / "sender"
        self.receiver = Path(folder.name) / "receiver"
        self.sender.mkdir()
        self.receiver.mkdir()

    def share(self, request, *, pack=False, operation_id="file-transfer.operation", actor=None):
        return self.api.share_participant_files(request,
            binding=actor or (self.fixture.author if pack else self.fixture.reader),
            operation_id=operation_id, workspace_root=str(self.sender if pack else self.receiver))

    def cut(self):
        return self.h.store.read_metadata()["current_project_commit"]

    def test_authored_bytes_travel_as_one_capture_with_original_recovery_and_no_scientific_write(self):
        texts = {"proof/height.py": "print('∑')\n".encode(), "table.bin": b"\0\xf0\xff\x02"}
        (self.sender / "proof").mkdir()
        for path, content in texts.items():
            (self.sender / path).write_bytes(content)
        request = {"operation": "pack_files", "paths": list(texts)}
        cut = self.cut()
        result = self.share(request, pack=True)
        self.assertEqual(result["status"], "packed", result)
        self.assertEqual(self.cut(), cut + 1)
        capture = read_raw_capture(self.h.store, capture_id=result["capture_handle"].removeprefix("capture:"))
        self.assertEqual(capture.provenance["participant_id"], self.fixture.author["participant_id"])
        self.assertEqual(capture.mission_id, self.h.mission_id)
        original = self.api.original_participant_operation("file-transfer.operation", binding=self.fixture.author)
        self.assertEqual([e["participant_operation"]["command_kind"] for e in original["effects"]], ["commit_raw_capture"])
        self.assertEqual([f["sha256"] for f in result["files"]], [hashlib.sha256(b).hexdigest() for b in texts.values()])
        self.assertEqual([f["byte_length"] for f in result["files"]], [len(b) for b in texts.values()])
        art = result["files"][1]["artifact_handle"]
        ordinary = self.api.execute_participant_research_read({"mode": "retrieve", "selection": {
            "mode": "read", "ids": [art], "purpose": "Read the original binary table."}},
            binding=self.fixture.reader, participant_query_context={"cursor_mac_key": "ef" * 32})
        self.assertEqual(ordinary["result"]["items"][0]["status"], "readable", ordinary)
        (self.sender / "table.bin").unlink()
        (self.sender / "proof/height.py").write_bytes(b"changed")
        self.assertEqual(self.share(request, pack=True), result)
        self.assertEqual(self.share({"operation": "pack_files", "paths": ["different"]}, pack=True)["error"]["code"],
                         "operation_conflict")
        self.assertEqual(self.share(request, pack=True, actor=self.fixture.reader)["error"]["code"], "operation_conflict")
        unpack = {"operation": "unpack_files", "capture_handle": result["capture_handle"], "destination": "received"}
        received = self.share(unpack, operation_id="file-transfer.receive")
        self.assertEqual(received["status"], "unpacked", received)
        self.assertEqual(received["files"], result["files"])
        for path, content in texts.items():
            self.assertEqual((self.receiver / "received" / path).read_bytes(), content)
        self.assertEqual(self.share(unpack, operation_id="file-transfer.receive"), received)
        (self.receiver / "received/table.bin").write_bytes(b"changed by recipient")
        self.assertEqual(self.share(unpack)["error"]["code"], "destination_unavailable")
        self.assertEqual((self.receiver / "received/table.bin").read_bytes(), b"changed by recipient")
        self.assertEqual(self.cut(), cut + 1)

    def test_formal_researcher_can_share_multimegabyte_custody_and_corruption_blocks_delivery(self):
        content = bytes(range(256)) * 12289
        (self.sender / "table.bin").write_bytes(content)
        reviewer = self.fixture.existing.actors["candidate_a1_reviewer"]
        result = self.share({"operation":"pack_files", "paths":["table.bin"]}, pack=True, actor=reviewer)
        self.assertEqual(result["status"], "packed", result)
        handle = result["capture_handle"]
        request = {"operation":"unpack_files", "capture_handle":handle, "destination":"incoming"}
        self.assertEqual(self.share(request, actor=reviewer)["status"], "unpacked")
        self.assertEqual((self.receiver / "incoming/table.bin").read_bytes(), content)
        with self.assertRaises(StaleCommandError):
            self.h.store.copy_raw_capture_artifact(None, cas=self.api._cas, mission_id="another-mission",
                capture_id=handle.removeprefix("capture:"), artifact_ordinal=0)
        physical = self.api._cas.path_for_digest(result["files"][0]["sha256"])
        physical.chmod(0o600)
        with physical.open("r+b") as out:
            out.seek(-1, 2)
            out.write(b"!")
        failed = self.share({**request, "destination":"bad"})
        self.assertEqual(failed["error"]["code"], "capture_integrity_error", failed)
        self.assertFalse((self.receiver / "bad").exists())

    def test_unavailable_unsafe_foreign_and_unrelated_material_yield_no_files(self):
        native = self.api.capture_participant_material_observation({
            "observation_id": "do-not-transfer", "content": "private source", "material_kind": "output"},
            binding=self.fixture.author)
        cut = self.cut()
        invalid = self.share({"operation": "pack_files", "paths": ["../private"]}, pack=True)
        self.assertEqual(invalid["error"]["code"], "invalid_request")
        missing = self.share({"operation": "pack_files", "paths": ["missing"]}, pack=True)
        self.assertEqual(missing["error"]["code"], "source_unavailable")
        for handle, code in [(native["material_id"], "capture_not_shared"),
                ("capture:raw-capture:" + "e" * 48, "capture_unavailable")]:
            result = self.share({"operation":"unpack_files", "capture_handle":handle, "destination":"inbox"})
            self.assertEqual(result["error"]["code"], code, result)
        self.assertEqual(list(self.receiver.iterdir()), [])
        self.assertEqual(self.cut(), cut)
