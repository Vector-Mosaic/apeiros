"""Scoped unit checks for the boundary between a retained index and a physical Store."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock
import sys

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE))
from research_core import discovery_continuity as dc
from research_core import discovery_feed as feed
from research_core.workspace_store import WorkspaceIntegrityError

spec = spec_from_file_location("continue_source", PACKAGE.parents[1] / "services/research-discovery/deploy/upkeep/continue_source.py")
operator = module_from_spec(spec)
spec.loader.exec_module(operator)

A, B, C, INDEX, GRANT = (c * 64 for c in "abcde")


def cut(n):
    return {"project_commit": n, "root_digest": f"{n:064x}", "canonical_authority_digest": "0" * 64,
            "transition_head_digest": f"{n+1:064x}"}


def edge(old, new, n, epoch):
    return {"source": old, "target": new, "grant_sha256": GRANT, "accepted_cut": cut(n), "writer_epoch": epoch}


def enrollment(*edges):
    return {"schema": dc.SCHEMA, "project": "p", "mission": "m", "index": INDEX, "origin": A, "transfers": list(edges)}


class DiscoveryContinuity(TestCase):
    def test_pending_checkpoint_survives_transfer_and_repeated_transfer_keeps_each_origin(self):
        history = enrollment(edge(A, B, 5, 2))
        transfer = {"status": "committed", "project_id": "p", "mission_id": "m", "operation_id": "abc",
                    "stopped_transfer_sha256": GRANT, "source_root_identity": B,
                    "target_root_identity": C, "accepted_cut": cut(11), "backup_manifest_sha256": "a" * 64, "writer_epoch": 7}
        def inspect(request):
            number = request["project_commit"]
            return {"transfer": transfer, "checkpoint": {**cut(11 if number is None else number), "root_identity": C}}
        identity = {"project_id": "p", "mission_id": "m", "root_identity": A}
        cursor = {"identity": identity, "index_id": INDEX, "recipe": feed.RECIPE, "schema_version": feed.SCHEMA,
                  "completed_binding": {**identity, **cut(4)},
                  "run": {"phase": "delta", "binding": {**identity, **cut(8), "source_physical_root_identity": B}}}
        request = {"project_id": "p", "mission_id": "m", "evidence": {"grant_sha256": GRANT}}
        with mock.patch.object(dc, "read_enrollment", return_value=history):
            _, continued = operator.verified_enrollment(request, cursor, INDEX, inspect)
            for n, expected in ((0,A), (5,A), (6,B), (11,B), (12,C)):
                self.assertEqual(dc.origin_at(continued, n), expected)
            with self.assertRaisesRegex(ValueError, "exact index"):
                operator.verified_enrollment(request, {**cursor, "index_id": C}, INDEX, inspect)
            cursor["run"]["binding"]["root_digest"] = "9" * 64
            with self.assertRaisesRegex(ValueError, "authenticated history"):
                operator.verified_enrollment(request, cursor, INDEX, inspect)

    def test_runtime_requires_enrolled_epoch_and_exact_accepted_cut_in_actual_store(self):
        doc = enrollment(edge(A, B, 8, 4))
        witness = {"stopped_transfer_sha256": GRANT, "source_root_identity": A, "target_root_identity": B,
                   "canonical_freshness_sha256": "0" * 64}
        def service(writer, accepted):
            return SimpleNamespace(project_id="p", _mission_id="m", _store=SimpleNamespace(
                read_stopped_transfer_writer=lambda epoch: writer, read_observation_cut=lambda **kwargs: accepted))
        with mock.patch.object(dc, "read_enrollment", return_value=doc):
            bound = service(witness, {**cut(8), "root_identity": B})
            historical = feed._scope(bound, {**cut(8), "root_identity": B})
            later = feed._scope(bound, {**cut(10), "root_identity": B})
            self.assertEqual(feed.source_identity(historical, "evidence:s@1"), feed.source_identity(later, "evidence:s@1"))
            self.assertEqual(dc.scientific_binding(historical)["root_identity"], A)
            self.assertEqual(dc.scientific_binding(later)["root_identity"], B)
            with self.assertRaisesRegex(WorkspaceIntegrityError, "another physical"):
                dc.enrolled_lineage(bound, C)
            with self.assertRaisesRegex(WorkspaceIntegrityError, "writer"):
                dc.enrolled_lineage(service({**witness, "stopped_transfer_sha256": B}, cut(8)), B)
            with self.assertRaisesRegex(WorkspaceIntegrityError, "cut differs"):
                dc.enrolled_lineage(service(witness, {**cut(7), "root_identity": B}), B)
