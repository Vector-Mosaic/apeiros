from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import owner_content_access as access  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.owner_content_index import OwnerContentIndex  # noqa: E402
from research_core.owner_content_projection import (  # noqa: E402
    DELEGATED_FAMILY_KINDS, PROFILE_DIGEST, PROJECTION_FIELDS, ROOT_KINDS,
)
from research_core.workspace_store import WorkspaceIntegrityError  # noqa: E402


PROJECT = "project.rh"
MISSION = "mission.access-fixture"


class OwnerContentAccessTests(unittest.TestCase):
    """Private Store-adapter tests, not custody, migration, or live-cut proof.

    Sources are explicitly supplied fixtures. The real content-addressed index
    and adapter are exercised, while exact source authentication is represented
    by a callback whose arguments and returned projections are checked here.
    """

    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.execute(
            "CREATE TABLE owner_content_index_node ("
            "node_digest TEXT PRIMARY KEY, node_kind TEXT, node_json TEXT)"
        )

    def _source(
        self, identity="evidence.first", *, kind="evidence", revision=1,
        origin=1, content="qualified lemma", title="", variants=None,
        document=None,
    ):
        if variants is None:
            variants = tuple(v for v in PROJECTION_FIELDS if kind in PROJECTION_FIELDS[v])
        fields = {
            variant: {"id": identity, "title": title, "content": content, "relationships": ""}
            for variant in variants
        }
        digest = hashlib.sha256(f"{kind}:{identity}@{revision}:{content}".encode()).hexdigest()
        return access.SourceProjection(
            PROJECT, MISSION, kind, identity, revision, digest, origin,
            {} if document is None else document, fields,
        )

    def _bootstrap(self, retained, current=None, *, cut=100):
        retained = tuple(retained)
        current = retained if current is None else tuple(current)
        self.connection.execute("BEGIN")
        try:
            descriptor = access.bootstrap_owner_content_index(
                self.connection, project_id=PROJECT, source_project_commit=cut,
                retained_sources=retained, current_sources=current,
            )
            self.connection.commit()
            return descriptor
        except BaseException:
            self.connection.rollback()
            raise

    def _delta(self, descriptor, delta):
        self.connection.execute("BEGIN")
        try:
            updated = access.apply_owner_content_delta(
                self.connection, descriptor=descriptor, delta=delta,
            )
            self.connection.commit()
            return updated
        except BaseException:
            self.connection.rollback()
            raise

    def _query(self, descriptor, sources=(), *, calls=None, **options):
        sources = tuple(sources)
        variant = {"root_v1": "root", "delegated_v1": "delegated"}.get(
            options.get("projection_variant"), options.get("projection_variant", "root"),
        )

        def authenticated(item):
            if calls is not None:
                calls.append(item)
            matches = [source for source in sources
                       if source.reference == item["reference"]
                       and source.origin_commit == item["projection_commit"]
                       and variant in source.fields]
            self.assertEqual(len(matches), 1, item)
            return matches[0]

        arguments = {
            "project_id": PROJECT, "mission_id": MISSION,
            "descriptor": descriptor, "projection_variant": "root",
            "kinds": ("evidence",), "fields": ("content",),
            "query": "lemma", "source_project_commit": 100,
            "revision_scope": "current_at_cut", "authenticated_source": authenticated,
        }
        arguments.update(options)
        return access.query_index_candidates(self.connection, **arguments)

    def _all_pages(self, descriptor, sources, *, page_size=2, **options):
        items = []
        after = None
        while True:
            page = self._query(descriptor, sources, after=after, page_size=page_size, **options)
            items.extend(page["items"])
            if not page["has_more"]:
                self.assertIsNone(page["next_after"])
                return items
            self.assertEqual(len(page["items"]), page_size)
            self.assertNotEqual(page["next_after"], after)
            after = page["next_after"]

    @staticmethod
    def _capture(*, pending=True):
        capture = {
            "capture_id": "capture.fixture", "project_id": PROJECT,
            "mission_id": MISSION, "executive_epoch_id": "epoch.one",
            "capture_kind": "output", "observation_id": "observation.one",
            "assignment_id": "assignment.one", "provenance": {},
            "completion": {"state": "completed"},
            "artifacts": [{"ordinal": 0, "role": "output", "logical_name": "output.txt", "blob_sha256": "a" * 64}],
        }
        descriptor = {
            "id": "capture:capture.fixture", "kind": "capture", "title": "capture.fixture",
            "capture_kind": "output", "origin_epoch_id": "epoch.one",
            "origin_epoch_state": "completed", "late_classification": None,
            "cut_relation": "after_latest_checkpoint",
            "pending_state": "current_pending" if pending else "fully_covered",
            "native_lineage": None,
            "artifacts": [{"handle": "capture-artifact:capture.fixture#0", "ordinal": 0,
                           "role": "output", "logical_name": "output.txt", "pending": pending}],
            "failed_interval_or_late_output": False,
            "trust_class": "custody_descriptor", "completeness": "descriptor",
        }
        return capture, descriptor

    def test_source_projection_requires_closed_supported_variants_and_fields(self):
        source = self._source()
        self.assertEqual(set(source.fields), {"root", "delegated"})
        self.assertEqual(source.handle, "evidence:evidence.first@1")
        self.assertEqual(source.reference, {
            "kind": "evidence", "identity": "evidence.first", "revision": 1,
            "payload_sha256": source.payload_digest,
        })
        for fields in (
            {}, {"unknown": source.fields["root"]},
            {"root": {"content": "partial"}},
            {"root": {**source.fields["root"], "body": "not authorized"}},
            {"root": {**source.fields["root"], "title": None}},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                replace(source, fields=fields)
        with self.assertRaisesRegex(ValueError, "unsupported projection"):
            self._source(kind="mission", variants=("delegated",))
        with self.assertRaisesRegex(ValueError, "source origin"):
            replace(source, source_origin_commit=source.origin_commit + 1)

    def test_strategy_projection_preserves_predecessor_sources_and_modern_selectors(self):
        from research_core.mission_frontier import _strategy_record
        from research_core.mission_interface import _readable_research_value
        from test_mission_frontier import _neutral_strategy_payload

        # Exact strategies[0] from systems/mathematical_research/contracts/
        # rh_autonomous_mission_seed.v1.json at
        # 0000000000000000000000000000000000000000, whose workspace_store
        # _mission_source_records and planned-write check preserve this payload.
        capsule = {
            "strategy_id": "strategy.rh.primary.6", "revision": 1,
            "mission_id": "mission.example.rh.fixture6", "branch_id": "branch.rh.primary.6",
            "is_current": True, "lifecycle": "active", "branch_revision": 1,
            "attention_state": "active",
            "decision_capsule": {
                "decision_class": "ordinary_continuation", "attention_transition": "continue",
                "selected_action": "Run a productive autonomous executive epoch against the current RH frontier.",
                "selected_ready_unit": {
                    "unit_kind": "source_work",
                    "exact_reference": "systems/mathematical_research/projects/riemann_hypothesis/research_state.json#project.active_target",
                    "question": "What is the highest-leverage unresolved mathematical question on the current RH frontier, and which investigation would most change the next decision?",
                    "decisive_discriminator": "The work produces a candidate lemma or derivation, resolves an open obligation, weakens or closes a route, or identifies a precise blocker and next experiment.",
                    "expected_decision_consequence": "Advance, redirect, or retire the route according to the mathematical result and its limitations.",
                    "stop_or_reconsideration_condition": "Change method or stop when the work only repackages known material or cannot identify a credible next mathematical experiment.",
                    "output_contract_sha256": "ef9147fa94a9bb8c3c4cc77ae8752301407059c1c67b99a5743b283acc3a0b0a",
                    "resolution_requirement_ref": None,
                },
                "exact_no_unit_reason": None,
                "concise_rationale": "Prioritize mathematical frontier change and use independent workers only when their distinct work can answer the current question.",
                "evidence_basis": [], "eligibility_frontier": [], "successor_mapping": None,
            },
            "decision_capsule_sha256": "72909255e00ced971c061510e789820edbf4868ab9faf5ad1e5a93dd33107db3",
        }
        # Same retained placeholder shape as test_dot6_successor_upgrade; using
        # its headless-revision form also tests exact revision preservation.
        placeholder = {"strategy_id": "strategy.rh.primary.6", "revision": 2,
                       "mission_id": "mission.example.rh.fixture6", "placeholder": True}

        def project(document, *, revision, origin, retired=None):
            return access.owner_source_projection(
                project_id=PROJECT, kind="strategy", identity=document["strategy_id"],
                revision=revision, payload_digest=hashlib.sha256(canonical_json_bytes(document)).hexdigest(),
                origin_commit=origin, document=document, retired_at_commit=retired,
                row={"predecessor_revision": None if revision == 1 else revision - 1,
                     "created_actor": "fixture", "created_at": "2026-08-20T13:12:56Z"},
            )

        sources = []
        for document, origin in ((capsule, 2), (placeholder, 4)):
            with self.subTest(revision=document["revision"]):
                with self.assertRaisesRegex(ValueError, "wrong closed shape"):
                    _strategy_record(document)
                frozen_bytes = canonical_json_bytes(document)
                source = project(document, revision=document["revision"], origin=origin, retired=8)
                self.assertEqual(canonical_json_bytes(source.document), frozen_bytes)
                self.assertEqual(source.reference, {
                    "kind": "strategy", "identity": document["strategy_id"],
                    "revision": document["revision"],
                    "payload_sha256": hashlib.sha256(frozen_bytes).hexdigest(),
                })
                self.assertEqual(source.origin_commit, origin)
                self.assertEqual(source.selected_at_commit, origin)
                self.assertEqual(source.retired_at_commit, 8)
                self.assertEqual(json.loads(source.fields["delegated"]["content"]), {
                    **_readable_research_value(document), "formal_requests": [],
                })
                sources.append(source)

        # Exercise the actual migration index owner, not just a preprojected
        # SourceProjection fixture. These sources are retired, not current.
        descriptor = self._bootstrap(sources, current=())
        for source, query in zip(sources, ("productive autonomous executive epoch", "placeholder")):
            result = self._query(
                descriptor, sources, projection_variant="delegated",
                mission_id=capsule["mission_id"], kinds=("strategy",),
                query=query, revision_scope="retained_history",
            )
            self.assertEqual([item["reference"] for item in result["items"]], [source.reference])
            self.assertEqual(result["items"][0]["source_origin_project_commit"], source.origin_commit)
        self.assertEqual(self._query(
            descriptor, sources, mission_id=capsule["mission_id"],
            kinds=("strategy",), fields=(), query="",
        )["items"], [])

        modern = dict(_neutral_strategy_payload(mission_id=MISSION))
        bet = {"bet": "retained formal bet", "discriminator": "exact discriminator", "owner_refs": [],
               "formal_request": {"purpose": "targeted_verification", "context_ref": {
                   "kind": "context", "identity": "context.formal", "revision": 2,
                   "payload_sha256": "a" * 64,
               }}}
        modern["selected_bets"] = [bet]
        # A non-current modern revision must retain the same real owner-derived
        # selector, never be treated as predecessor provenance because of age.
        modern_source = project(modern, revision=3, origin=9, retired=12)
        self.assertEqual(json.loads(modern_source.fields["delegated"]["content"])["formal_requests"], [{
            "selected_bet_sha256": hashlib.sha256(canonical_json_bytes(bet)).hexdigest(),
            "bet": bet["bet"], "discriminator": bet["discriminator"],
            "purpose": "targeted_verification", "context_retrieval_handle": "context:context.formal@2",
        }])
        for malformed in (
            {key: value for key, value in modern.items() if key != "kind"},
            {**modern, "kind": "wrong_strategy"},
            {**capsule, "selected_bets": []},
            {**capsule, "schema_version": 1},
            {**placeholder, "placeholder": False},
            {**placeholder, "unrecognized": True},
        ):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                project(malformed, revision=malformed.get("revision", 3), origin=9)
        with self.assertRaises(ValueError):
            project(capsule, revision=2, origin=9)

    def test_inventory_and_lexical_entries_cover_root_nine_and_delegated_eight(self):
        self.assertEqual(set(ROOT_KINDS), {
            "mission", "strategy", "branch", "candidate", "context", "evidence",
            "session", "capture", "capture-annotation",
        })
        self.assertEqual(set(DELEGATED_FAMILY_KINDS.values()), {
            "strategy", "branch", "candidate", "context", "evidence",
            "capture", "capture-annotation", "capture-artifact",
        })
        sources = tuple(self._source(
            identity=f"fixture.{kind}", kind=kind,
            revision=0 if kind in {"capture", "capture-artifact"} else 1,
            content=f"unique-{kind}",
        ) for kind in sorted(set(ROOT_KINDS) | set(DELEGATED_FAMILY_KINDS.values())))
        descriptor = self._bootstrap(sources)
        for variant, kinds in (("root_v1", ROOT_KINDS), ("delegated_v1", tuple(DELEGATED_FAMILY_KINDS.values()))):
            with self.subTest(variant=variant):
                inventory = self._all_pages(
                    descriptor, sources, projection_variant=variant,
                    kinds=kinds, fields=(), query="",
                )
                self.assertEqual({item["reference"]["kind"] for item in inventory}, set(kinds))
                self.assertEqual(len(inventory), len(kinds))
                for kind in kinds:
                    result = self._query(
                        descriptor, sources, projection_variant=variant,
                        kinds=kinds, query=f"unique-{kind}",
                    )
                    # Substring matching intentionally lets capture also match
                    # capture-annotation/artifact; the requested family must not disappear.
                    self.assertIn(kind, {item["reference"]["kind"] for item in result["items"]})

    def test_root_capture_occurrence_keeps_immutable_reference_and_source_origin(self):
        capture, root = self._capture()
        sources = access.capture_source_projections(
            project_id=PROJECT, capture=capture, origin_commit=3,
            root_descriptor=root, projection_commit=7,
        )
        delegated, root_source, artifact = sources
        self.assertEqual(set(delegated.fields), {"delegated"})
        self.assertEqual(set(root_source.fields), {"root"})
        self.assertEqual(set(artifact.fields), {"delegated"})
        self.assertEqual(root_source.reference, delegated.reference)
        self.assertEqual(root_source.handle, delegated.handle)
        self.assertEqual(root_source.reference["revision"], 0)
        self.assertEqual((delegated.origin_commit, root_source.origin_commit), (3, 7))
        self.assertEqual(root_source.source_origin_commit, 3)
        self.assertEqual(artifact.handle, "capture-artifact:capture.fixture#0")
        self.assertEqual(artifact.reference["revision"], 0)
        descriptor = self._bootstrap(sources)
        result = self._query(descriptor, sources, kinds=("capture",), query="current_pending")
        self.assertEqual(len(result["items"]), 1)
        item = result["items"][0]
        self.assertEqual(item["reference"], delegated.reference)
        self.assertEqual(item["source_origin_project_commit"], 3)
        self.assertEqual(item["projection_commit"], 7)
        self.assertEqual(item["origin_project_commit"], 7)

    def test_current_delta_preserves_retained_revisions_and_fixed_descriptor_pages(self):
        old = self._source(origin=2)
        sibling = self._source("evidence.second", origin=3)
        first_descriptor = self._bootstrap((old, sibling))
        first_page = self._query(first_descriptor, (old, sibling), page_size=1)
        self.assertEqual(first_page["items"][0]["reference"], old.reference)
        self.assertTrue(first_page["has_more"])

        new = self._source(revision=2, origin=4, content="corrected lemma")
        descriptor = self._delta(first_descriptor, access.OwnerContentDelta(
            removed_current=(old,), added_retained=(new,), added_current=(new,),
        ))
        fixed_page = self._query(
            first_descriptor, (old, sibling), after=first_page["next_after"], page_size=1,
        )
        self.assertEqual([item["reference"] for item in fixed_page["items"]], [sibling.reference])
        self.assertFalse(fixed_page["has_more"])
        current = self._all_pages(descriptor, (old, new, sibling), page_size=1)
        self.assertEqual([item["reference"] for item in current], [new.reference, sibling.reference])
        retained = self._all_pages(
            descriptor, (old, new, sibling), page_size=1, revision_scope="retained_history",
        )
        self.assertEqual([item["reference"] for item in retained], [old.reference, new.reference, sibling.reference])
        access.verify_owner_content_relation(
            self.connection, descriptor=descriptor,
            retained_sources=(old, sibling, new), current_sources=(new, sibling),
        )

    def test_capture_delta_replaces_only_root_occurrence_not_custody_or_delegated_membership(self):
        capture, pending = self._capture()
        sources = access.capture_source_projections(
            project_id=PROJECT, capture=capture, origin_commit=2,
            root_descriptor=pending, projection_commit=3,
        )
        delegated, old, artifact = sources
        descriptor = self._bootstrap(sources)
        _, covered = self._capture(pending=False)
        new = access.capture_source_projections(
            project_id=PROJECT, capture=capture, origin_commit=2,
            root_descriptor=covered, projection_commit=5,
        )[1]
        changed = self._delta(descriptor, access.OwnerContentDelta(
            removed_current=(old,), added_retained=(new,), added_current=(new,),
        ))
        self.assertEqual(self._query(changed, (*sources, new), kinds=("capture",), query="current_pending")["items"], [])
        current = self._query(changed, (*sources, new), kinds=("capture",), query="fully_covered")
        self.assertEqual(current["items"][0]["projection_commit"], 5)
        retained = self._query(
            changed, (*sources, new), kinds=("capture",), query="current_pending",
            revision_scope="retained_history",
        )
        self.assertEqual(retained["items"][0]["projection_commit"], 3)
        delegated_items = self._query(
            changed, (*sources, new), kinds=("capture",), projection_variant="delegated",
            query="", fields=(),
        )["items"]
        self.assertEqual(len(delegated_items), 1)
        self.assertEqual(delegated_items[0]["projection_commit"], 2)
        access.verify_owner_content_relation(
            self.connection, descriptor=changed, retained_sources=(*sources, new),
            current_sources=(delegated, new, artifact),
        )

    def test_prebootstrap_capture_selects_inventory_successor_even_without_lexical_match(self):
        capture, pending = self._capture()
        delegated, old, artifact = access.capture_source_projections(
            project_id=PROJECT, capture=capture, origin_commit=2,
            root_descriptor=pending, projection_commit=2,
        )
        _, covered = self._capture(pending=False)
        new = access.capture_source_projections(
            project_id=PROJECT, capture=capture, origin_commit=2,
            root_descriptor=covered, projection_commit=5,
        )[1]
        sources = (delegated, old, artifact, new)
        descriptor = self._bootstrap(
            sources, current=(delegated, new, artifact), cut=6,
        )

        def no_immutable_head_shortcut(_reference, _cut):
            self.fail("root Capture current selection must use occurrence inventory")

        options = {
            "kinds": ("capture",), "prebootstrap_current": True,
            "head_at_cut": no_immutable_head_shortcut,
        }
        calls = []
        at_four = self._query(
            descriptor, sources, query="current_pending", source_project_commit=4,
            calls=calls, **options,
        )
        self.assertEqual([item["projection_commit"] for item in at_four["items"]], [2])
        self.assertEqual(at_four["items"][0]["reference"], delegated.reference)
        self.assertEqual([item["projection_commit"] for item in calls], [2])
        with self.assertRaisesRegex(WorkspaceIntegrityError, "projection occurrence changed"):
            self._query(
                descriptor, query="current_pending", source_project_commit=4,
                authenticated_source=lambda _item: new, **options,
            )
        calls.clear()
        at_six = self._query(
            descriptor, sources, query="current_pending", source_project_commit=6,
            calls=calls, **options,
        )
        self.assertEqual(at_six["items"], [])
        self.assertEqual(calls, [])
        covered_at_six = self._query(
            descriptor, sources, query="fully_covered", source_project_commit=6,
            **options,
        )
        self.assertEqual([item["projection_commit"] for item in covered_at_six["items"]], [5])
        for cut, expected_occurrence in ((4, 2), (6, 5)):
            with self.subTest(inventory_cut=cut):
                inventory = self._query(
                    descriptor, sources, query="", fields=(),
                    source_project_commit=cut, **options,
                )
                self.assertEqual([item["projection_commit"] for item in inventory["items"]], [expected_occurrence])
        retained = self._query(
            descriptor, sources, kinds=("capture",), query="current_pending",
            revision_scope="retained_history", source_project_commit=6,
        )
        self.assertEqual([item["projection_commit"] for item in retained["items"]], [2])

        occurrence_reads = []

        def exact_occurrence(custody, source_cut, occurrence):
            self.assertEqual(custody, delegated.document)
            occurrence_reads.append((source_cut, occurrence))
            return pending if occurrence == 2 else covered

        with patch.object(access, "read_authenticated_source", return_value=delegated) as custody_read:
            default_path = self._query(
                descriptor, query="current_pending", source_project_commit=4,
                authenticated_source=None, root_capture_projection=exact_occurrence,
                **options,
            )
            self.assertEqual(default_path["items"][0]["capture_descriptor"], pending)
            custody_read.assert_called_once_with(
                self.connection, project_id=PROJECT, reference=delegated.reference,
                indexed_origin_commit=2,
            )
        self.assertEqual(occurrence_reads, [(4, 2)])

    def test_pending_capture_projection_requires_explicit_finalization_including_empty(self):
        capture, pending = self._capture()
        delegated, old, artifact = access.capture_source_projections(
            project_id=PROJECT, capture=capture, origin_commit=2,
            root_descriptor=pending, projection_commit=2,
        )
        sources = (delegated, old, artifact)
        descriptor = self._bootstrap(sources)
        evidence = replace(self._source(origin=5), selected_at_commit=5)
        pending_delta = access.OwnerContentDelta(
            added_retained=(evidence,), added_current=(evidence,),
            pending_capture_projection=True,
        )
        with self.assertRaisesRegex(WorkspaceIntegrityError, "not completed its root Capture projection"):
            self._delta(descriptor, pending_delta)
        _, covered = self._capture(pending=False)
        new = access.capture_source_projections(
            project_id=PROJECT, capture=capture, origin_commit=2,
            root_descriptor=covered, projection_commit=5,
        )[1]
        finalized = access.with_capture_projection_changes(pending_delta, ((old, new),))
        self.assertFalse(finalized.pending_capture_projection)
        self.assertTrue(pending_delta.pending_capture_projection)
        self.assertEqual(finalized.removed_current, (old,))
        self.assertEqual(finalized.added_retained, (evidence, new))
        self.assertEqual(finalized.added_current, (evidence, new))
        changed = self._delta(descriptor, finalized)
        access.verify_owner_content_relation(
            self.connection, descriptor=changed, retained_sources=(*sources, evidence, new),
            current_sources=(delegated, artifact, evidence, new),
        )
        explicitly_empty = access.with_capture_projection_changes(pending_delta, ())
        self.assertFalse(explicitly_empty.pending_capture_projection)
        self.assertEqual(explicitly_empty.added_retained, (evidence,))
        self.assertEqual(explicitly_empty.added_current, (evidence,))
        unchanged_capture = self._delta(descriptor, explicitly_empty)
        access.verify_owner_content_relation(
            self.connection, descriptor=unchanged_capture,
            retained_sources=(*sources, evidence), current_sources=(*sources, evidence),
        )

    def test_lexical_field_union_pages_unique_exact_refs_after_positional_filter(self):
        sources = (
            self._source("evidence.a", content="abcde", title="ABCDE"),
            self._source("evidence.b", content="different", title="abcde"),
            self._source("evidence.c", content="abcde", title="different"),
            self._source("evidence.d", content="abc--bcd--cde", title="different"),
            self._source("evidence.e", content="no matching grams", title="different"),
        )
        descriptor = self._bootstrap(sources)
        calls = []
        items = self._all_pages(
            descriptor, sources, page_size=1, fields=("title", "content", "title"),
            query="AbCdE", calls=calls,
        )
        self.assertEqual([item["reference"] for item in items], [source.reference for source in sources[:3]])
        self.assertEqual([item["matched_fields"] for item in items], [
            ["title", "content"], ["title"], ["content"],
        ])
        self.assertEqual({item["reference"]["identity"] for item in calls}, {"evidence.a", "evidence.b", "evidence.c"})
        # Each page may authenticate one extra match to prove continuation, but
        # neither a gram-only false candidate nor an unrelated source is loaded.
        self.assertLessEqual(len(calls), len(items) + 2)
        self.assertEqual(len({item["handle"] for item in items}), 3)

    def test_inventory_never_loads_source_bodies_and_applies_origin_cut(self):
        sources = (self._source("evidence.a", origin=2), self._source("evidence.b", origin=4))
        descriptor = self._bootstrap(sources)

        def no_source_load(_item):
            self.fail("inventory must not invoke source-body authentication")

        with patch.object(access, "read_authenticated_source", side_effect=AssertionError("body load")):
            items = self._all_pages(
                descriptor, (), page_size=1, query="", fields=(),
                authenticated_source=no_source_load, source_project_commit=3,
                revision_scope="retained_history",
            )
        self.assertEqual([item["reference"] for item in items], [sources[0].reference])
        self.assertEqual(items[0]["matched_fields"], [])

    def test_lexical_candidates_fail_closed_on_wrong_scope_exact_ref_origin_or_field(self):
        source = self._source()
        descriptor = self._bootstrap((source,))
        false_sources = (
            (replace(source, project_id="project.other"), "source/scope"),
            (replace(source, mission_id="mission.other"), "source/scope"),
            (replace(source, revision=2), "source/scope"),
            (replace(source, payload_digest="f" * 64), "source/scope"),
            (replace(source, origin_commit=2), "source origin"),
            (replace(source, fields={"root": {**source.fields["root"], "content": "unrelated"}}), "positional match"),
        )
        for false_source, message in false_sources:
            with self.subTest(false_source=false_source), self.assertRaisesRegex(WorkspaceIntegrityError, message):
                self._query(descriptor, authenticated_source=lambda _item: false_source)

    def test_prebootstrap_current_uses_retained_origins_and_exact_head_selector(self):
        old = self._source(origin=2)
        new = self._source(revision=2, origin=8)
        descriptor = self._bootstrap((old, new), current=(new,))
        head_checks = []

        def head_at_cut(reference, cut):
            head_checks.append((reference, cut))
            return reference == old.reference and cut == 5

        result = self._query(
            descriptor, (old, new), source_project_commit=5,
            prebootstrap_current=True, head_at_cut=head_at_cut,
        )
        self.assertEqual([item["reference"] for item in result["items"]], [old.reference])
        self.assertEqual(head_checks, [(old.reference, 5)])
        with self.assertRaisesRegex(ValueError, "historical head"):
            self._query(descriptor, (old, new), prebootstrap_current=True)

    def test_evidence_creation_selection_and_retirement_have_distinct_historical_cuts(self):
        old = replace(self._source(origin=2), selected_at_commit=2)
        unselected = self._source(revision=2, origin=5, content="corrected lemma")
        created_descriptor = self._bootstrap((old, unselected), current=(old,), cut=5)

        def is_current(descriptor, source, cut):
            return access.source_is_current_at_cut(
                self.connection, project_id=PROJECT, mission_id=MISSION,
                reference=source.reference, cut=cut, descriptor=descriptor,
            )

        self.assertTrue(is_current(created_descriptor, old, 5))
        self.assertFalse(is_current(created_descriptor, unselected, 4))
        self.assertFalse(is_current(created_descriptor, unselected, 5))
        self.assertIsNone(unselected.selected_at_commit)

        selected = replace(unselected, selected_at_commit=6)
        selected_descriptor = self._delta(created_descriptor, access.OwnerContentDelta(
            removed_current=(old,), removed_retained=(unselected,),
            added_retained=(selected,), added_current=(selected,),
        ))
        self.assertEqual(selected.reference, unselected.reference)
        self.assertEqual(selected.origin_commit, 5)
        self.assertEqual(selected.document, unselected.document)
        self.assertEqual(selected.fields, unselected.fields)
        for cut in (2, 4, 5):
            with self.subTest(cut=cut):
                self.assertTrue(is_current(selected_descriptor, old, cut))
                self.assertFalse(is_current(selected_descriptor, selected, cut))
        self.assertFalse(is_current(selected_descriptor, old, 6))
        self.assertTrue(is_current(selected_descriptor, selected, 6))
        # The old sealed descriptor still carries the unselected metadata.
        self.assertTrue(is_current(created_descriptor, old, 5))
        self.assertFalse(is_current(created_descriptor, unselected, 5))

        retired = replace(selected, retired_at_commit=8)
        retired_descriptor = self._delta(selected_descriptor, access.OwnerContentDelta(
            removed_current=(selected,), removed_retained=(selected,),
            added_retained=(retired,),
        ))
        self.assertTrue(is_current(retired_descriptor, retired, 7))
        self.assertFalse(is_current(retired_descriptor, retired, 8))
        self.assertFalse(is_current(retired_descriptor, old, 8))
        self.assertTrue(is_current(selected_descriptor, selected, 7))
        self.assertEqual(retired.reference, selected.reference)

        for cut, expected in ((5, [old.reference]), (6, [selected.reference]),
                              (7, [selected.reference]), (8, [])):
            with self.subTest(historical_current_cut=cut):
                page = self._query(
                    retired_descriptor, (old, retired), source_project_commit=cut,
                    prebootstrap_current=True,
                    head_at_cut=lambda reference, source_cut: access.source_is_current_at_cut(
                        self.connection, project_id=PROJECT, mission_id=MISSION,
                        reference=reference, cut=source_cut, descriptor=retired_descriptor,
                    ),
                )
                self.assertEqual([item["reference"] for item in page["items"]], expected)
        access.verify_owner_content_relation(
            self.connection, descriptor=retired_descriptor,
            retained_sources=(old, retired), current_sources=(),
        )

    def test_retained_selection_metadata_replacement_requires_exact_preimage(self):
        old = replace(self._source(origin=2), selected_at_commit=2)
        unselected = self._source(revision=2, origin=5)
        descriptor = self._bootstrap((old, unselected), current=(old,), cut=5)
        selected = replace(unselected, selected_at_commit=6)
        with self.assertRaisesRegex(WorkspaceIntegrityError, "exact removal preimage"):
            self._delta(descriptor, access.OwnerContentDelta(added_retained=(selected,)))
        with self.assertRaisesRegex(WorkspaceIntegrityError, "removal differs"):
            self._delta(descriptor, access.OwnerContentDelta(removed_retained=(selected,)))
        access.verify_owner_content_relation(
            self.connection, descriptor=descriptor,
            retained_sources=(old, unselected), current_sources=(old,),
        )

    def test_mutation_requires_writer_transaction_and_bootstrap_rejects_wrong_cut(self):
        source = self._source()
        descriptor = OwnerContentIndex(self.connection, PROFILE_DIGEST).descriptor()
        with self.assertRaisesRegex(WorkspaceIntegrityError, "writer transaction"):
            access.apply_owner_content_delta(
                self.connection, descriptor=descriptor,
                delta=access.OwnerContentDelta(added_retained=(source,)),
            )
        with self.assertRaisesRegex(WorkspaceIntegrityError, "migration transaction"):
            access.bootstrap_owner_content_index(
                self.connection, project_id=PROJECT, source_project_commit=1,
                retained_sources=(source,), current_sources=(source,),
            )
        for bad in (replace(source, project_id="project.other"), replace(source, origin_commit=2)):
            with self.subTest(source=bad), self.assertRaisesRegex(WorkspaceIntegrityError, "authenticated cut"):
                self._bootstrap((bad,), cut=1)

    def test_complete_relation_audit_detects_source_omission_not_just_valid_graph(self):
        first = self._source()
        second = self._source("evidence.second")
        descriptor = self._bootstrap((first,))
        with self.assertRaisesRegex(WorkspaceIntegrityError, "omitted an eligible source"):
            access.verify_owner_content_relation(
                self.connection, descriptor=descriptor,
                retained_sources=(first, second), current_sources=(first,),
            )
        with self.assertRaisesRegex(WorkspaceIntegrityError, "differs from independently derived"):
            access.verify_owner_content_relation(
                self.connection, descriptor=descriptor,
                retained_sources=(), current_sources=(first,),
            )


if __name__ == "__main__":
    unittest.main()
