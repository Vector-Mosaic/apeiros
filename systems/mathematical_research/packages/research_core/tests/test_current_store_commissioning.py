"""Small current-participant/native Store commissioning, without provider effects.

Run only on the selected RH staging owner or against the exact staged installed
candidate under its commissioning exception. The controller must authenticate
that product and supply its source commit. This fixture does not discover a Git
checkout, manufacture a worker bundle, or qualify formal Attempts. Its fixed
historical schema12 input follows the existing native publication + registered13
transition; every new scientific write uses actual current participant authority.
The selected output directory retains the original isolated Store and report.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import re
import sys
import unittest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for root in (PACKAGE_ROOT, TEST_ROOT):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from research_core import native_store, native_store_profile, workspace_store
from research_core.mission_interface import MissionInterface
from research_core.operation_timing import capture_operation_timing
from research_core.research_model import deep_thaw
from research_core.release_native_runtime import release_native_environment
from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding
from test_workspace_organization_store import organization_store_fixture


def commission_current_store(output_root: Path, *, source_commit: str,
                             producer_release_root: Path | None = None,
                             runtime_release_root: Path | None = None) -> dict:
    """Execute one bounded fixture; return facts, never an environment-wide pass."""
    if re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
        raise ValueError("source_commit must be the admitted installed product's full SHA")
    if (not output_root.is_absolute() or output_root != output_root.resolve(strict=True)
            or not output_root.is_dir() or any(output_root.iterdir())):
        raise ValueError("output_root must be an existing empty exact absolute directory")
    if (producer_release_root is None) != (runtime_release_root is None):
        raise ValueError("producer and runtime releases must be selected together")
    if runtime_release_root is not None and runtime_release_root.name != source_commit:
        raise ValueError("runtime release must match the admitted source identity")
    state = output_root / "state"
    state.mkdir()
    check = unittest.TestCase()
    progress = output_root / "progress.log"

    def phase(message):
        with progress.open("a", encoding="utf-8") as stream:
            stream.write(message + "\n")
            stream.flush()

    with ExitStack() as runtimes:
        phase("1/5: fixed schema12 native publication and registered schema13 transition")
        try:
            if producer_release_root is None:
                h = organization_store_fixture(check, quiesced=True,
                    commissioning_parent=state, commissioning_source_commit=source_commit)
            else:
                # Authenticate each real immutable runtime through the existing
                # descriptor owner. Exit the producer before entering its successor;
                # an ambient override cannot substitute for either selection.
                with release_native_environment(producer_release_root):
                    h = organization_store_fixture(check, quiesced=True,
                        commissioning_parent=state, commissioning_source_commit=source_commit)
                    with h.store.snapshot_connection() as connection:
                        producer_library_sha256 = native_store.bridge_for(connection).library_sha256
                runtimes.enter_context(release_native_environment(runtime_release_root))
            interface = MissionInterface.open(h.store.paths.root, h.store.project_id, h.mission_id,
                canonical_snapshot=h.fixture.canonical_snapshot)
            interface.admit_participant_runtime()
            h.lease = interface._writer_lease()
            h.fixture.lease = h.lease
            h.role1 = h.bootstrap()
            check.assertEqual(h.store.read_metadata()["schema_version"], 13)
            check.assertIsNone(h.store.read_active_executive_epoch(h.mission_id))
            with h.store.snapshot_connection() as connection:
                check.assertTrue(native_store_profile.has_profile(connection))
                library_sha256 = native_store.bridge_for(connection).library_sha256
                witness = deep_thaw(native_store_profile.witness(connection))
                if producer_release_root is not None:
                    check.assertEqual(witness["native_sha256"], producer_library_sha256)
                    check.assertNotEqual(library_sha256, producer_library_sha256)

            phase("2/5: current participant write, exact original replay and native read/write")
            original = h.prepare_context(h.role1, context_id="context.commissioning.current",
                purpose="Native commissioning original Straße fixed input; no mathematical claim.",
                operation_id="commissioning.context.original")
            with capture_operation_timing() as timings:
                committed = h.commit_prepared_context(original)
            for stage in ("native_apply", "native_finalize"):
                check.assertGreater(timings.snapshot()[stage]["calls"], 0)
                check.assertEqual(timings.snapshot()[stage]["failed_calls"], 0)
            first = h.store.read_context_revision("context.commissioning.current")
            cut = committed.project_commit
            before = dict(h.store.read_metadata())
            replay = h.commit_prepared_context(original)
            check.assertTrue(replay.replayed)
            check.assertEqual((replay.command_id, replay.project_commit, replay.root_digest),
                              (committed.command_id, committed.project_commit, committed.root_digest))
            check.assertEqual(dict(h.store.read_metadata()), before)
            receipt = h.store.read_mission_participant_operation(mission_id=h.mission_id,
                operation_id=original.operation_id, binding=h.role1)
            check.assertEqual(receipt["state"], "effects_recorded")
            check.assertFalse(receipt["may_reexecute_original_request"])
            check.assertEqual(receipt["original_binding"], h.role1)

            phase("3/5: immutable history, expected-head rejection and exact references")
            stale_head = h.prepare_context(h.role1, context_id="context.commissioning.current",
                purpose="This stale replacement must never commit.", operation_id="commissioning.context.stale-head")
            replacement = h.save_context(h.role1, context_id="context.commissioning.current",
                purpose="Native commissioning replacement fixed input; no mathematical claim.",
                operation_id="commissioning.context.replacement")
            before = dict(h.store.read_metadata())
            with check.assertRaises(workspace_store.StaleCommandError):
                h.commit_prepared_context(stale_head)
            check.assertEqual(dict(h.store.read_metadata()), before)
            check.assertEqual(h.store.read_context_revision("context.commissioning.current", revision=1), first)
            check.assertEqual(receipt["effects"][0]["participant_operation"]["owner_references"], ({
                "kind": "context", "identity": "context.commissioning.current", "revision": 1,
                "payload_sha256": first["payload_digest"]},))

            phase("4/5: real writer release/reclaim fences a prepared old lease")
            stale_writer = h.prepare_context(h.role1, context_id="context.commissioning.stale-writer",
                purpose="This retired writer must never publish.", operation_id="commissioning.context.stale-writer")
            metadata = h.store.read_metadata()
            h.store.release_writer(h.lease, expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            h.lease = h.store.claim_writer(owner=stable_principal_owner_binding(attest_current_principal()),
                creation_basis="isolated current Store commissioning continuation",
                expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            h.fixture.lease = h.lease
            before = dict(h.store.read_metadata())
            with check.assertRaises(workspace_store.StaleWriterError):
                h.commit_prepared_context(stale_writer)
            check.assertEqual(dict(h.store.read_metadata()), before)

            phase("5/5: cold constructor and native historical/current searches")
            reopened = workspace_store.WorkspaceStore.open(h.store.paths,
                expected_project_id=h.store.project_id)
            check.assertEqual(reopened.read_context_revision("context.commissioning.current", revision=1), first)
            current = reopened.read_context_revision("context.commissioning.current")
            check.assertEqual(current["revision"], 2)
            check.assertNotEqual(current["payload_digest"], first["payload_digest"])
            with check.assertRaises(workspace_store.StaleCommandError):
                reopened.read_context_revision("context.commissioning.current", revision=999)
            with capture_operation_timing() as reads, reopened.direct_recovery_read_scope():
                for query, selected_cut, revision in (
                    ("commissioning original strasse", cut, 1), ("replacement fixed input", replacement.project_commit, 2)):
                    page = reopened.read_owner_content_search_page(mission_id=h.mission_id,
                        projection_variant="root", kinds=("context",), fields=("content",),
                        query=query, source_project_commit=selected_cut, revision_scope="current_at_cut")
                    check.assertEqual([(item["reference"]["identity"], item["reference"]["revision"])
                        for item in page["items"]], [("context.commissioning.current", revision)])
            check.assertGreater(reads.snapshot()["native_read"]["calls"], 0)
            check.assertEqual(reads.snapshot()["native_read"]["failed_calls"], 0)
            with reopened.snapshot_connection() as connection:
                check.assertEqual(deep_thaw(native_store_profile.witness(connection)), witness)
                check.assertEqual(native_store.bridge_for(connection).library_sha256, library_sha256)
            report = {
                "status": "passed", "scope": "isolated current participant native Store",
                "controller_admitted_source_commit": source_commit,
                "native_library_sha256": library_sha256,
                "workspace_root": str(h.store.paths.root), "schema_version": 13,
                "historical_input": "genuine registered schema12 fixture, native publication, authenticated13 transition",
                "original_operation": original.operation_id, "original_project_commit": cut,
                "replacement_project_commit": replacement.project_commit,
                "first_payload_sha256": first["payload_digest"],
                "current_payload_sha256": current["payload_digest"],
                "native_profile_witness": witness,
                "provider_effects": "none", "formal_attempt_qualified": False,
                "scientific_claim": "none", "production_data": "none",
            }
            if producer_release_root is not None:
                report["native_transition"] = {
                    "producer_release_root": str(producer_release_root),
                    "runtime_release_root": str(runtime_release_root),
                    "original_producer_native_sha256": producer_library_sha256,
                    "runtime_native_sha256": library_sha256,
                    "original_producer_preserved": True,
                }
        finally:
            # Releases this fixture's actual writer and closes/removes disposable
            # extraction inputs. The explicitly selected original Store remains.
            check.assertTrue(check.doCleanups(), "fixture resource close/release failed")
        report["final_lifecycle"] = workspace_store.WorkspaceStore.open(h.store.paths).read_metadata()["lifecycle"]
        check.assertEqual(report["final_lifecycle"], "quiesced")
        (output_root / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        phase("complete: original isolated Store and report retained; no provider or scientific effect")
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--producer-release-root", type=Path)
    parser.add_argument("--runtime-release-root", type=Path)
    args = parser.parse_args()
    print(json.dumps(commission_current_store(args.output_root, source_commit=args.source_commit,
                     producer_release_root=args.producer_release_root,
                     runtime_release_root=args.runtime_release_root),
                     indent=2, sort_keys=True))
