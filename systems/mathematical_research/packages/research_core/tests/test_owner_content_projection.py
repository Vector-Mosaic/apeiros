from __future__ import annotations

import hashlib
import itertools
import sys
import unittest
from unittest import mock
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import mission_retrieval
from research_core.executive_orientation import semantic_owner_document
from research_core.json_support import canonical_json_bytes
from research_core.mission_interface import MissionInterface, _readable_content
from research_core.mission_operation_contract import (
    HISTORICAL_RELATIONSHIP_KINDS, HISTORICAL_SEARCH_FIELDS,
    HISTORICAL_SOURCE_FAMILIES, ROOT_RETRIEVAL_KINDS,
)
from research_core.owner_content_projection import (
    CHECKPOINT_PRESENCE_FIELDS, DELEGATED_FAMILY_KINDS,
    DELEGATED_LEGACY_DEFAULT_FIELDS, PROFILE_DIGEST, PROJECTION_FIELDS,
    PROJECTION_PROFILE, ROOT_DEFAULT_FIELDS, ROOT_KINDS, SEARCH_FIELDS,
    current_checkpoint_fields, matching_fields, project_delegated_artifact_fields,
    project_delegated_capture_fields, project_delegated_fields,
    project_delegated_owner_fields, project_root_capture_fields,
    project_root_owner_fields, projection_profile_digest,
    project_selected_owner_fields, project_selected_capture_fields,
)
from research_core.research_model import deep_thaw
from research_core.workspace_store import _DIRECT_CHECKPOINT_UNRESOLVED_FIELDS


def reference(kind: str, identity: str = "fixture", revision: int = 2) -> dict:
    return {"kind": kind, "identity": identity, "revision": revision, "payload_sha256": "a" * 64}


def artifact() -> dict:
    return {"ordinal": 0, "role": "output", "logical_name": "rare-artifact-match", "blob_sha256": "b" * 64}


def capture() -> dict:
    return {
        "capture_id": "fixture-capture", "project_id": "project.rh",
        "mission_id": "mission.rh", "executive_epoch_id": "epoch.one",
        "capture_kind": "output", "observation_id": "observation.one",
        "assignment_id": "rare-capture-match",
        "provenance": {"parent_thread_id": "parent", "child_thread_id": "child", "root_thread_id": "root"},
        "completion": {"state": "completed"}, "artifacts": [artifact()],
    }


def root_capture(*, pending: bool = True) -> dict:
    return {
        "id": "capture:fixture-capture", "kind": "capture", "title": "rare-capture-match",
        "capture_kind": "output", "origin_epoch_id": "epoch.one",
        "origin_epoch_state": "failed_before_checkpoint",
        "late_classification": "after_failed_terminal",
        "cut_relation": "after_latest_checkpoint",
        "pending_state": "current_pending" if pending else "fully_covered",
        "native_lineage": {"parent_thread_id": "parent", "child_thread_id": "child", "root_thread_id": "root"},
        "artifacts": [{"handle": "capture-artifact:fixture-capture#0", "ordinal": 0, "role": "output", "logical_name": "rare-artifact-match", "pending": pending}],
        "failed_interval_or_late_output": pending,
        "trust_class": "custody_descriptor", "completeness": "descriptor",
    }


def owner_documents() -> dict[str, dict]:
    exact = reference("evidence", "theorem", 1)
    return {
        "mission": {"purpose": "unique-mission", "lifecycle": "active", "effective": True, "autonomous": True},
        "strategy": {"integrated_comparison": "unique-strategy", "selected_bets": [], "owner_refs": [exact]},
        "branch": {"question": "unique-branch", "owner_refs": [exact]},
        "candidate": {"exact_statement": "unique-candidate", "normalization": "literal-normalization", "supporting_refs": [exact]},
        "context": {"purpose": "unique-context", "question": "parent", "indispensable_ground": [exact], "known_omissions": []},
        "evidence": {"subtype": "evidence_meaning", "subject": {"claim": "unique-evidence"}, "exact_scope": "literal-scope", "limitations": ["qualification"], "non_inferences": []},
        "session": {"lifecycle": "open", "selected_bet": {"bet": "unique-session"}, "context_ref": reference("context")},
        "capture-annotation": {"annotation_id": "fixture", "capture_id": "fixture-capture", "annotation_kind": "reviewed_no_current_semantic_delta", "exact_scope": "unique-capture-annotation", "lifecycle": "active"},
    }


class OwnerContentProjectionTests(unittest.TestCase):
    def test_selected_owner_projection_matches_complete_variants_for_every_field_subset(self):
        for kind, original in owner_documents().items():
            document = {**original, "extra_mathematics": 'Straße αλφα ctxh1/private {"proof":"literal"}'}
            formal = [{"selected_bet_sha256": "c" * 64, "bet": "Formal Straße",
                       "discriminator": "α", "purpose": "fixture", "context_retrieval_handle": "context:formal@1"}]
            for variant in ("root", "delegated"):
                if kind not in PROJECTION_FIELDS[variant]:
                    continue
                complete = (project_root_owner_fields(reference(kind), document) if variant == "root" else
                    project_delegated_owner_fields(reference(kind), document, strategy_formal_requests=formal))
                for size in range(1, len(SEARCH_FIELDS) + 1):
                    for fields in itertools.combinations(SEARCH_FIELDS, size):
                        with self.subTest(kind=kind, variant=variant, fields=fields):
                            selected = project_selected_owner_fields(
                                reference(kind), document, variant=variant, fields=fields,
                                strategy_formal_requests=formal,
                            )
                            self.assertEqual(selected, {field: complete[field] for field in fields})

    def test_selected_capture_projection_matches_metadata_only_complete_variants(self):
        custody = capture()
        cases = (
            ("root", None, root_capture(), project_root_capture_fields(root_capture())),
            ("delegated", None, None, project_delegated_capture_fields(custody)),
            ("delegated", artifact(), None, project_delegated_artifact_fields(custody["capture_id"], artifact())),
        )
        for variant, selected_artifact, descriptor, complete in cases:
            for size in range(1, len(SEARCH_FIELDS) + 1):
                for fields in itertools.combinations(SEARCH_FIELDS, size):
                    with self.subTest(variant=variant, artifact=selected_artifact, fields=fields):
                        selected = project_selected_capture_fields(
                            custody, variant=variant, fields=fields,
                            root_descriptor=descriptor, artifact=selected_artifact,
                        )
                        self.assertEqual(selected, {field: complete[field] for field in fields})

    def test_id_only_projection_validates_but_does_not_render_content(self):
        with (
            mock.patch("research_core.executive_orientation.semantic_owner_document", side_effect=AssertionError("root content rendered")),
            mock.patch("research_core.mission_interface._readable_content", side_effect=AssertionError("delegated content rendered")),
            mock.patch("research_core.mission_interface._readable_research_value", side_effect=AssertionError("Strategy content rendered")),
        ):
            for kind, document in owner_documents().items():
                for variant in PROJECTION_FIELDS:
                    if kind in PROJECTION_FIELDS[variant]:
                        self.assertEqual(project_selected_owner_fields(
                            reference(kind), document, variant=variant, fields=("id",), strategy_formal_requests=(),
                        ), {"id": f"{kind}:fixture@2"})
            for variant in ("root", "delegated"):
                self.assertEqual(project_selected_capture_fields(
                    capture(), variant=variant, fields=("id",),
                    root_descriptor=root_capture() if variant == "root" else None,
                ), {"id": "capture:fixture-capture"})

    def test_selected_projection_keeps_unselected_source_validation(self):
        cases = (
            ("context", {"schema_version": 3}, ValueError),
            ("context", {"owner_source_references": [{"reference": reference("branch")}]}, KeyError),
            ("candidate", {"supporting_refs": [{"kind": "context", "identity": "c", "revision": "invalid",
                "payload_sha256": "a" * 64, "selection": {"mode": "treatments", "treatment_ids": ["bridge"]}}]}, ValueError),
            ("capture-annotation", {"annotation_id": "fixture"}, KeyError),
            ("evidence", {"source_navigation": {"items": [{}]}}, KeyError),
            ("evidence", {"subtype": "evidence_meaning", "subject": {"dependencies": [{
                "kind": "context", "identity": "c", "revision": "invalid", "payload_sha256": "a" * 64,
                "selection": {"mode": "treatments", "treatment_ids": ["bridge"]},
            }]}}, ValueError),
        )
        for kind, document, error in cases:
            for variant in ("root", "delegated"):
                with self.subTest(kind=kind, variant=variant), self.assertRaises(error):
                    project_selected_owner_fields(reference(kind), document, variant=variant, fields=("id",))
        with self.assertRaisesRegex(ValueError, "formal selectors"):
            project_selected_owner_fields(reference("strategy"), {}, variant="root", fields=("id",))
        with self.assertRaises(ValueError):
            project_selected_capture_fields({**capture(), "raw_body": "forbidden"}, variant="delegated", fields=("id",))
        for binding in ({}, {"attempt_result_ref": {}, "raw_capture_ref": None},
                        {"attempt_result_ref": {"attempt_id": "attempt", "attempt_state": "completed"}, "raw_capture_ref": {}}):
            document = {"terminal_binding": binding}
            with self.subTest(binding=binding), self.assertRaises(KeyError):
                project_root_owner_fields(reference("session"), document)
            with self.subTest(binding=binding), self.assertRaises(KeyError):
                project_selected_owner_fields(reference("session"), document, variant="root", fields=("id",))

    def test_selected_evidence_validation_does_not_expand_reserved_subject_fields(self):
        document = {"subtype": "candidate_a1_triage", "subject": {"dependencies": [{
            "kind": "context", "identity": "c", "revision": "invalid", "payload_sha256": "a" * 64,
            "selection": {"mode": "treatments", "treatment_ids": ["bridge"]},
        }]}}
        # dependencies is not in this subtype's semantic subject projection;
        # its exact reference plus selection is not a delegated edge either.
        for variant in ("root", "delegated"):
            complete = (project_root_owner_fields(reference("evidence"), document) if variant == "root" else
                        project_delegated_owner_fields(reference("evidence"), document))
            self.assertEqual(project_selected_owner_fields(
                reference("evidence"), document, variant=variant, fields=("id",),
            ), {"id": complete["id"]})

    def test_capture_id_only_projection_retains_unselected_metadata_and_relationship_rejections(self):
        malformed = []
        empty_identity = capture()
        empty_identity["capture_id"] = ""
        malformed.append(empty_identity)
        wrong_artifact = capture()
        wrong_artifact["artifacts"][0]["ordinal"] = "invalid"
        malformed.append(wrong_artifact)
        broken_reference = capture()
        broken_reference["completion"]["details"] = {
            "kind": "evidence", "identity": "proof", "revision": "invalid", "payload_sha256": "a" * 64,
        }
        malformed.append(broken_reference)
        wrong_lineage = capture()
        wrong_lineage["native_lineage"] = {"parent_thread_id": "another", "child_thread_id": "child"}
        malformed.append(wrong_lineage)
        for custody in malformed:
            # Establish that each is rejected by the former full-source route.
            with self.subTest(capture=custody), self.assertRaises(ValueError):
                project_delegated_capture_fields(custody)
            for variant in ("root", "delegated"):
                with self.subTest(variant=variant, capture=custody), self.assertRaises(ValueError):
                    project_selected_capture_fields(
                        custody, variant=variant, fields=("id",),
                        root_descriptor=root_capture() if variant == "root" else None,
                    )

    def test_profile_closes_every_existing_kind_field_and_default(self):
        self.assertEqual(ROOT_KINDS, ROOT_RETRIEVAL_KINDS)
        self.assertEqual(SEARCH_FIELDS, HISTORICAL_SEARCH_FIELDS)
        self.assertEqual(tuple(DELEGATED_FAMILY_KINDS), HISTORICAL_SOURCE_FAMILIES)
        self.assertEqual(set(PROJECTION_FIELDS["root"]), set(ROOT_KINDS))
        self.assertEqual(set(PROJECTION_FIELDS["delegated"]), set(DELEGATED_FAMILY_KINDS.values()))
        normalized = mission_retrieval._normalized({"mode": "search", "query": "x", "purpose": "fixture"})
        self.assertEqual(normalized["fields"], list(ROOT_DEFAULT_FIELDS))
        self.assertEqual(set(normalized["kinds"]), set(ROOT_KINDS))
        self.assertEqual(DELEGATED_LEGACY_DEFAULT_FIELDS, ("title", "content"))
        self.assertNotIn("capture-artifact", PROJECTION_FIELDS["root"])
        self.assertNotIn("mission", PROJECTION_FIELDS["delegated"])
        self.assertNotIn("session", PROJECTION_FIELDS["delegated"])

    def test_profile_digest_binds_closed_contract(self):
        self.assertEqual(PROFILE_DIGEST, hashlib.sha256(canonical_json_bytes(PROJECTION_PROFILE)).hexdigest())
        self.assertEqual(projection_profile_digest(), PROFILE_DIGEST)
        altered = deep_thaw(PROJECTION_PROFILE)
        altered["raw_body_search"] = True
        self.assertNotEqual(PROFILE_DIGEST, hashlib.sha256(canonical_json_bytes(altered)).hexdigest())
        with self.assertRaises(TypeError):
            PROJECTION_PROFILE["raw_body_search"] = True

    def test_all_root_owner_fields_match_actual_search_projector(self):
        for kind, document in owner_documents().items():
            with self.subTest(kind=kind):
                ref = reference(kind)
                # Independent oracle: the retrieval entrypoint now delegates to
                # the helper under test, so invoking it would be tautological.
                expected = {
                    "id": f"{kind}:fixture@2", "title": "fixture",
                    "content": canonical_json_bytes(semantic_owner_document(kind, document)).decode(),
                    "relationships": canonical_json_bytes([
                        {"id": f"{edge['kind']}:{edge['identity']}", "revision": edge["revision"]}
                        for edge in MissionInterface._exact_references_in(document)
                    ]).decode(),
                }
                actual = project_root_owner_fields(ref, document)
                self.assertEqual(actual, expected)
                self.assertEqual(matching_fields(actual, f"unique-{kind}", ROOT_DEFAULT_FIELDS), ("content",))

    def test_root_and_delegated_content_are_deliberately_not_unified(self):
        document = {"question": "math", "nonclaims": ["provenance is not proof"], "lifecycle": "open", "extra_math": "old-readable-field", "owner_refs": [reference("evidence")]}
        root = project_root_owner_fields(reference("branch"), document)
        delegated = project_delegated_owner_fields(reference("branch"), document)
        self.assertEqual(root["content"], canonical_json_bytes(semantic_owner_document("branch", document)).decode())
        self.assertEqual(delegated["content"], _readable_content(document))
        self.assertNotIn("old-readable-field", root["content"])
        self.assertIn("old-readable-field", delegated["content"])
        self.assertNotIn('"lifecycle"', delegated["content"])

    def test_context_v3_discovery_excludes_observed_current_head_only(self):
        historical = reference("evidence", "historical-theorem", 1)
        observed = reference("evidence", "historical-theorem", 2)
        def source(ref, roles, dependency=None):
            return {"reference": ref, "selection": None, "roles": roles, "why": "Exact selected use", "dependency": dependency}
        document = {
            "schema_version": 3, "kind": "first_class_context",
            "project_id": "project.rh", "mission_id": "mission.rh", "context_id": "fixture",
            "purpose": "Scientific understanding", "question": "Parent program",
            "treatments": {"bridge": {"question": "Does the theorem compose?", "account": "Qualified claim", "qualifications": ["Exact historical normalization"], "sources": [
                source(historical, ["reliance"], {"observed_current_reference": observed, "change_that_matters": "qualification", "dependent_judgment": "composition"}),
                source(reference("evidence", "recognized", 1), ["recognition"]),
                source(reference("evidence", "background", 1), ["history"]),
            ]}},
            "exposed_treatments": [], "known_omissions": [], "restricted_uses": [],
            "restrictions": [], "independence_treatment": {"method": "exact source comparison"},
        }
        fields = project_root_owner_fields(reference("context"), document)
        self.assertIn('"revision":1', fields["relationships"])
        self.assertNotIn('"revision":2', fields["relationships"])
        self.assertIn("evidence:recognized", fields["relationships"])
        self.assertIn("evidence:background", fields["relationships"])
        delegated = project_delegated_owner_fields(reference("context"), document)
        self.assertIn("evidence:historical-theorem@1", delegated["relationships"])
        self.assertNotIn("evidence:historical-theorem@2", delegated["relationships"])
        self.assertIn("evidence:recognized@1", delegated["relationships"])
        self.assertIn("evidence:background@1", delegated["relationships"])
        self.assertIn("/treatments/bridge/sources/0/reference", delegated["relationships"])
        for variant, complete in (("root", fields), ("delegated", delegated)):
            for size in range(1, len(SEARCH_FIELDS) + 1):
                for selection in itertools.combinations(SEARCH_FIELDS, size):
                    self.assertEqual(project_selected_owner_fields(
                        reference("context"), document, variant=variant, fields=selection,
                    ), {field: complete[field] for field in selection})

    def test_selected_evidence_relationships_preserve_readable_navigation(self):
        # The sealed search source is the owner document, not the exact-read
        # sidecar. Exact readers add authenticated navigation after semantic
        # projection, without passing its public handles through the generic
        # readable-content filter (which deliberately removes internal handles).
        document = owner_documents()["evidence"]
        navigation = mission_retrieval.evidence_source_navigation(({
            "source_ordinal": 0, "capture_id": "capture.fixture", "artifact_ordinal": 0,
            "exact_scope": {"description": "Straße"},
        },))
        for variant in ("root", "delegated"):
            complete = (project_root_owner_fields(reference("evidence"), document) if variant == "root"
                        else project_delegated_owner_fields(reference("evidence"), document))
            self.assertNotIn("source_navigation", complete["content"])
            self.assertNotIn("capture-artifact:", complete["relationships"])
            for selection in (("id",), ("relationships",), ("content",), ("content", "relationships")):
                with self.subTest(variant=variant, selection=selection):
                    self.assertEqual(project_selected_owner_fields(
                        reference("evidence"), document, variant=variant, fields=selection,
                    ), {field: complete[field] for field in selection})

        readable = {**semantic_owner_document("evidence", document), "source_navigation": navigation}
        item = {"id": "evidence:fixture@2", "kind": "evidence", "title": "fixture",
                "readable_content": canonical_json_bytes(readable).decode("utf-8")}
        self.assertEqual(MissionInterface._historical_document(item), readable)
        self.assertEqual(MissionInterface._historical_explicit_edges(
            item, ("capture_artifact",), authoritative_document=document,
        ), ({"relationship_kind": "capture_artifact", "source_id": "evidence:fixture@2",
             "target_id": "capture-artifact:capture.fixture#0",
             "source_path": "/source_navigation/items/0/handle"},))

        # Putting that derived sidecar into the sealed owner source is not an
        # accepted workaround: complete and selected search keep its existing
        # malformed-navigation rejection rather than indexing new authority.
        contaminated = {**document, "source_navigation": navigation}
        with self.assertRaises(KeyError):
            project_delegated_owner_fields(reference("evidence"), contaminated)
        for variant in ("root", "delegated"):
            with self.subTest(contaminated_variant=variant), self.assertRaises(KeyError):
                project_selected_owner_fields(
                    reference("evidence"), contaminated, variant=variant, fields=("id",),
                )

    def test_delegated_owner_and_annotation_relationship_parity(self):
        for kind, document in owner_documents().items():
            if kind in {"mission", "session", "strategy"}:
                continue
            with self.subTest(kind=kind):
                result = project_delegated_owner_fields(reference(kind), document)
                authoritative = document if kind != "capture-annotation" else {key: document[key] for key in ("annotation_id", "capture_id", "exact_scope")}
                item = {"id": result["id"], "kind": kind, "title": result["title"], "readable_content": result["content"]}
                expected = MissionInterface._historical_explicit_edges(item, HISTORICAL_RELATIONSHIP_KINDS, authoritative_document=authoritative)
                self.assertEqual(result["relationships"], canonical_json_bytes(expected).decode())
                self.assertIn(f"{kind}:fixture@1", result["relationships"])

    def test_strategy_cannot_silently_drop_formal_selectors(self):
        document = owner_documents()["strategy"]
        with self.assertRaisesRegex(ValueError, "formal selectors"):
            project_delegated_owner_fields(reference("strategy"), document)
        selectors = [{"selected_bet_sha256": "c" * 64, "bet": "formal-bet", "discriminator": "exact-discriminator", "purpose": "formal-purpose", "context_retrieval_handle": "context:formal@1"}]
        result = project_delegated_owner_fields(reference("strategy"), document, strategy_formal_requests=selectors)
        self.assertIn("c" * 64, result["content"])
        self.assertIn("context:formal@1", result["content"])
        self.assertIn("formal-bet", result["content"])

    def test_root_capture_fields_keep_dynamic_metadata_and_null_lineage(self):
        descriptor = root_capture()
        result = project_root_capture_fields(descriptor)
        self.assertEqual(result, {"id": descriptor["id"], "title": descriptor["title"], "content": canonical_json_bytes(descriptor).decode(), "relationships": canonical_json_bytes(descriptor["native_lineage"]).decode()})
        changed = project_root_capture_fields(root_capture(pending=False))
        self.assertNotEqual(result["content"], changed["content"])
        self.assertEqual(result["id"], changed["id"])
        self.assertIn("current_pending", result["content"])
        self.assertIn("fully_covered", changed["content"])
        descriptor["native_lineage"] = None
        self.assertEqual(project_root_capture_fields(descriptor)["relationships"], "null")

    def test_root_capture_descriptor_rejects_raw_body_extension(self):
        descriptor = root_capture()
        descriptor["body"] = "must not be indexed"
        with self.assertRaises(ValueError):
            project_root_capture_fields(descriptor)
        descriptor = root_capture()
        descriptor["artifacts"][0]["content_bytes"] = b"must not be indexed"
        with self.assertRaises(ValueError):
            project_root_capture_fields(descriptor)

    def test_delegated_capture_metadata_retains_exact_existing_title_and_lineage(self):
        metadata = capture()
        result = project_delegated_capture_fields(metadata)
        expected = {**metadata, "native_lineage": {"parent_thread_id": "parent", "child_thread_id": "child"}}
        self.assertEqual(result["id"], "capture:fixture-capture")
        self.assertEqual(result["title"], "fixture-capture")
        self.assertEqual(result["content"], _readable_content(expected))
        self.assertIn("rare-capture-match", result["content"])
        self.assertNotIn("current_pending", result["content"])
        self.assertEqual(metadata, capture())

    def test_delegated_capture_metadata_preserves_current_participant_lineage(self):
        metadata = capture()
        lineage = {"root_thread_id": "native.participant", "parent_thread_id": "native.helper.parent",
                   "child_thread_id": "native.helper.child"}
        metadata["provenance"] = {"native_thread_id": lineage["root_thread_id"], "native_lineage": lineage}
        result = project_delegated_capture_fields(metadata)
        self.assertEqual(result["content"], _readable_content({**metadata, "native_lineage": lineage}))
        self.assertEqual(result["id"], "capture:fixture-capture")

    def test_delegated_artifact_is_metadata_only_even_for_raw_allowed_caller(self):
        result = project_delegated_artifact_fields("fixture-capture", artifact())
        self.assertEqual(result["id"], "capture-artifact:fixture-capture#0")
        self.assertEqual(result["title"], "rare-artifact-match")
        self.assertIn("withheld by delegated historical read policy", result["content"])
        self.assertNotIn("b" * 64, result["content"])
        with self.assertRaisesRegex(ValueError, "captured bodies"):
            project_delegated_fields({"id": result["id"], "kind": "capture-artifact", "title": result["title"], "readable_content": "private raw mathematical output"}, authoritative_document={"capture_id": "fixture-capture", "artifact": artifact()})
        with self.assertRaises(ValueError):
            project_delegated_artifact_fields("fixture-capture", {**artifact(), "content_bytes": b"raw"})

    def test_substring_matching_preserves_json_boundaries_casefold_and_short_terms(self):
        values = {"id": "branch:abc@1", "title": "Straße", "content": '{"a":"alpha","b":"beta"}', "relationships": "[]"}
        self.assertEqual(matching_fields(values, "STRASSE", SEARCH_FIELDS), ("title",))
        self.assertEqual(matching_fields(values, 'alpha","b":', SEARCH_FIELDS), ("content",))
        self.assertEqual(matching_fields(values, "@1", SEARCH_FIELDS), ("id",))
        self.assertEqual(matching_fields(values, "[", SEARCH_FIELDS), ("relationships",))
        self.assertEqual(matching_fields(values, "no-match", SEARCH_FIELDS), ())
        with self.assertRaises(ValueError):
            matching_fields(values, "", SEARCH_FIELDS)

    def test_checkpoint_presence_is_exact_existing_authored_field_predicate(self):
        self.assertEqual(deep_thaw(CHECKPOINT_PRESENCE_FIELDS), {key: list(value) for key, value in _DIRECT_CHECKPOINT_UNRESOLVED_FIELDS.items()})
        self.assertEqual(current_checkpoint_fields("candidate", {"gaps": ["missing lemma"], "obligations": [], "objections": ["counterexample"], "circularity_risks": []}), ("gaps", "objections"))
        self.assertEqual(current_checkpoint_fields("context", {"known_omissions": [], "treatments": {"open": {"question": "unfinished science"}}}), ())
        self.assertEqual(current_checkpoint_fields("context", {"known_omissions": ["missing source"]}), ("known_omissions",))
        self.assertEqual(current_checkpoint_fields("branch", {"known_omissions": ["not this owner field"]}), ())


if __name__ == "__main__":
    unittest.main()
