"""Focused fixture contract checks; execute through the RH staging owner."""
from __future__ import annotations

from pathlib import Path
import ast
import copy
import hashlib
import os
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import datetime as real_datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import retained_rebuild_fixture as fixture
import retained_rebuild_fixture_qualify as consumer
import retained_rebuild_fixture_evaluate as evaluator_consumer
from research_core import retained_rebuild_contract as contract
from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.owner_content_projection import project_root_owner_fields, project_delegated_owner_fields
from research_core.retained_rebuild_contract import (
    COMPLETION_SCHEMA, RESULT_SCHEMA, _failure, request_digest, safe_failure, unavailable_measurements,
)
from research_core.workspace_recovery import PortableBackupVerificationReport
from research_core.retained_rebuild_runtime import ALGORITHM_ID
from test_retained_rebuild_job import request_fixture


class RetainedRebuildFixtureContractTests(unittest.TestCase):
    def test_closed_profile_registry_is_literal_bounded_and_preserves_tiny(self):
        tree = ast.parse(Path(fixture.__file__).read_text(encoding="utf-8"))
        registry = next(node.value for node in tree.body if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "FIXTURE_PROFILES" for target in node.targets))
        self.assertEqual(ast.literal_eval(registry), fixture.FIXTURE_PROFILES)
        expected = {"tiny-v1": (1, 3, None), "lifecycle-v1": (1, 4, None),
            "breadth-small-v1": (8, 4, 16384), "breadth-medium-v1": (16, 4, 16384), "skew-v1": (2, 4, 262144)}
        self.assertEqual(set(fixture.FIXTURE_PROFILES), set(expected))
        for identity, shape in expected.items():
            profile = fixture.fixture_profile(identity)
            self.assertEqual((profile["owners"], profile["revisions_per_owner"], profile["question_bytes"]), shape)
            self.assertEqual(profile["creator_admission"], "bounded_lifecycle" if identity in {"tiny-v1", "lifecycle-v1"}
                else "bounded_pilot" if identity == "breadth-small-v1" else "scale_cost_pending")
            self.assertEqual(fixture.fixture_profile_digest(identity), hashlib.sha256(canonical_json_bytes(profile)).hexdigest())
            self.assertEqual(profile["resources"]["workers"], 2 if identity == "tiny-v1" else 4)
            self.assertEqual(profile["resources"]["memory_bytes"], 536870912 if identity == "tiny-v1" else 6442450944)
            profile["resources"]["workers"] = 99
            self.assertNotEqual(fixture.fixture_profile(identity)["resources"]["workers"], 99)
        tiny = fixture.fixture_profile("tiny-v1")
        self.assertEqual(tiny["resources"], fixture.FIXTURE_RESOURCES)
        self.assertEqual((tiny["ballast_contexts"], tiny["ballast_text_bytes"]), (8, 256))
        self.assertEqual(fixture.LONG_TEXT, "x" * 65535 + "Straße" + "y" * 65535 + "Σίσυφος")
        for identity in ("breadth-large", "../tiny-v1", 1, None):
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                fixture.fixture_profile(identity)

    def test_profile_binding_and_scale_cost_gate_precede_creator_effects(self):
        arguments = dict(job_id="1" * 32, release_sha="2" * 40, native_sha256="3" * 64,
            filesystem_capability_file=Path("/job/filesystem-capability.json"), filesystem_capability_sha256="4" * 64)
        for identity, digest in (("lifecycle-v1", None), ("lifecycle-v1", "0" * 64),
                ("breadth-medium-v1", fixture.fixture_profile_digest("breadth-medium-v1")),
                ("skew-v1", fixture.fixture_profile_digest("skew-v1"))):
            with self.subTest(identity=identity, digest=digest), patch.object(fixture, "_prepared_source") as prepared, \
                    patch.object(fixture, "_claim_fixture_root") as claim, self.assertRaises(ValueError):
                fixture.create_fixture(Path("/job/fixture"), **arguments,
                    fixture_profile_id=identity, fixture_profile_sha256=digest)
            prepared.assert_not_called()
            claim.assert_not_called()
        with ExitStack() as stack:
            effects = [stack.enter_context(patch.object(fixture, name)) for name in
                ("_prepared_source", "_admitted_filesystem", "_claim_fixture_root", "_new_store")]
            with self.assertRaises(contract.RebuildContractError):
                fixture.create_fixture(Path("/job/fixture"), **arguments,
                    fixture_profile_id="tiny-v1")
            for effect in effects:
                effect.assert_not_called()
            effects[0].side_effect = RuntimeError("prepared-source sentinel")
            with self.assertRaisesRegex(RuntimeError, "prepared-source sentinel"):
                fixture.create_fixture(Path("/job/fixture"), **arguments,
                    fixture_profile_id="lifecycle-v1",
                    fixture_profile_sha256=fixture.fixture_profile_digest("lifecycle-v1"))
            effects[0].assert_called_once()
            for effect in effects[1:]:
                effect.assert_not_called()
        with patch.object(fixture, "_prepared_source", side_effect=RuntimeError("admitted pilot sentinel")), \
                self.assertRaisesRegex(RuntimeError, "admitted pilot sentinel"):
            fixture.create_fixture(Path("/job/fixture"), **arguments, fixture_profile_id="breadth-small-v1",
                fixture_profile_sha256=fixture.fixture_profile_digest("breadth-small-v1"))
        self.assertEqual(fixture._profile_binding("tiny-v1", None), {})
        digest = fixture.fixture_profile_digest("lifecycle-v1")
        argv = ["--fixture-root", "/job/fixture", "--job-id", "1" * 32, "--release-sha", "2" * 40,
            "--native-sha256", "3" * 64, "--filesystem-capability-file", "/job/filesystem-capability.json",
            "--filesystem-capability-sha256", "4" * 64, "--fixture-profile-id", "lifecycle-v1",
            "--fixture-profile-sha256", digest]
        with patch.object(fixture, "create_fixture", return_value={"request_sha256": "5" * 64}) as create, \
                patch.object(fixture, "_durable_json") as publish, patch("builtins.print"):
            self.assertEqual(fixture.main(argv), 0)
        self.assertEqual(create.call_args.kwargs["fixture_profile_id"], "lifecycle-v1")
        self.assertEqual(create.call_args.kwargs["fixture_profile_sha256"], digest)
        self.assertEqual(publish.call_args.args[1]["fixture_profile_sha256"], digest)

    def test_wave_literals_sizes_scope_and_expected_history_are_authored(self):
        for identity in ("lifecycle-v1", "breadth-small-v1", "breadth-medium-v1", "skew-v1"):
            profile = fixture.fixture_profile(identity)
            size = 0
            for owner in range(profile["owners"]):
                for revision in (1, 2, 3, 4):
                    question = fixture._wave_question(profile, owner, revision)
                    size += len(question.encode("utf-8"))
                    self.assertEqual(fixture.TOKEN in question, revision != 2)
                    self.assertEqual("strasse" in question.casefold(), revision != 2)
                    self.assertEqual("σίσυφοσ" in question.casefold(), revision != 2)
                    if profile["question_bytes"] is not None:
                        self.assertEqual(len(question.encode("utf-8")), profile["question_bytes"])
                    else:
                        self.assertEqual(question, "Membership absent at this cut." if revision == 2 else fixture.SHORT_QUESTION)
            self.assertLessEqual(size, profile["case_bounds"]["wave_question_bytes_upper_bound"])
            search, inventory = fixture._wave_cases(profile, [3, 4, 5, 6, 7], 8, 12)
            rows = [row for row in search if row["queries"][0] == fixture.TOKEN and row["revision_scope"] == "current_at_cut"]
            self.assertEqual([len(row["references"]) for row in rows], [0, profile["owners"], 0, profile["owners"], profile["owners"], profile["owners"]])
            retained = [row for row in search if row["queries"][0] == fixture.TOKEN and row["revision_scope"] == "retained_history"]
            self.assertEqual([len(row["references"]) for row in retained], [0, profile["owners"], profile["owners"], 2 * profile["owners"], 3 * profile["owners"], 3 * profile["owners"]])
            self.assertEqual([ref[2] for ref in retained[-1]["references"] if ref[1] == fixture.CONTEXT], [1, 3, 4])
            self.assertTrue(all(row["references"] == sorted(row["references"]) for row in search + inventory))
            self.assertLess(len(canonical_json_bytes({"search_cases": search, "inventory_cases": inventory})), 48 * 1024)
        reference = {"kind": "context", "identity": fixture.SCOPE_CONTEXT, "revision": 1, "payload_sha256": "a" * 64}
        document = {"mission_id": fixture.MISSION, "purpose": "fixed scope sentinel", "question": "",
            "notes": fixture.SCOPE_TOKEN, "restricted_uses": ""}
        self.assertNotIn(fixture.SCOPE_TOKEN, project_root_owner_fields(reference, document)["content"])
        self.assertIn(fixture.SCOPE_TOKEN, project_delegated_owner_fields(reference, document)["content"])

    def test_page_oracle_drains_empty_windows_and_rejects_incomplete_or_duplicate_results(self):
        keys = [["context", "a", 1], ["context", "b", 1], ["context", "c", 1]]
        item = lambda key: {"reference": dict(zip(("kind", "identity", "revision"), key))}
        pages = [
            {"items": [], "has_more": True, "next_after": ["context", "0", 1]},
            {"items": [item(key) for key in keys[:2]], "has_more": True, "next_after": keys[1]},
            {"items": [item(keys[2])], "has_more": False, "next_after": None},
        ]
        read, check, progress = Mock(side_effect=copy.deepcopy(pages)), Mock(), Mock()
        fixture._assert_pages(read, keys, max_pages=4, check=check, progress=progress)
        self.assertEqual([call.args[0] for call in read.call_args_list], [None, ["context", "0", 1], keys[1]])
        self.assertEqual(check.call_count, 3)
        self.assertEqual([call.args[0] for call in progress.call_args_list],
            ["oracle_pages", "oracle_pages", "oracle_pages", "oracle_streams"])
        progress.reset_mock()
        with self.assertRaises(OSError):
            fixture._assert_pages(Mock(side_effect=OSError("read failure")), keys, max_pages=4,
                check=lambda: None, progress=progress)
        progress.assert_not_called()
        cases = [
            [{"items": [item(keys[0])], "has_more": False, "next_after": None}],
            [{"items": [item(keys[0]), item(keys[0])], "has_more": False, "next_after": None}],
            [{"items": [item(keys[1]), item(keys[0])], "has_more": False, "next_after": None}],
            [{"items": [item(key) for key in keys] + [item(["context", "extra", 1])], "has_more": False, "next_after": None}],
            [pages[0], pages[0]],
            [{"items": [item(key) for key in keys], "has_more": False, "next_after": keys[-1]}],
            [{"items": [], "has_more": True, "next_after": None}],
        ]
        for ordinal, invalid in enumerate(cases):
            with self.subTest(ordinal=ordinal), self.assertRaises(AssertionError):
                fixture._assert_pages(Mock(side_effect=invalid), keys, max_pages=4, check=lambda: None)
        with self.assertRaisesRegex(AssertionError, "work bound"):
            fixture._assert_pages(Mock(return_value=pages[0]), [], max_pages=1, check=lambda: None)
        # Legacy expectations no longer silently filter foreign owner matches.
        store = Mock()
        store.direct_recovery_read_scope.return_value.__enter__ = Mock()
        store.direct_recovery_read_scope.return_value.__exit__ = Mock(return_value=False)
        store.read_owner_content_search_page.return_value = {"items": [item(["context", "foreign", 1])],
            "has_more": False, "next_after": None}
        with self.assertRaises(AssertionError):
            fixture.assert_literal_search(store, [{"cut": 3, "query": fixture.TOKEN,
                "revision_scope": "current_at_cut", "context_revisions": []}])

    def test_wave_oracle_exercises_complete_search_inventory_and_capture_pages(self):
        profile = fixture.fixture_profile("lifecycle-v1")
        search, inventory = fixture._wave_cases(profile, [3, 4, 5, 6, 7], 8, 12)
        oracle = {"schema": fixture.ORACLE_SCHEMA, "context_id": fixture.CONTEXT, "mission_id": fixture.MISSION,
            "fixture_profile_id": "lifecycle-v1", "fixture_profile_sha256": fixture.fixture_profile_digest("lifecycle-v1"),
            "wave_cuts": [3, 4, 5, 6, 7], "scope_cut": 8, "source_cut": 12, "terminal_cut": 9,
            "empty_string_field": "restricted_uses", "empty_string_value_retained": True,
            "captures": [{"capture_id": "a", "cut": 10}, {"capture_id": "b", "cut": 11}, {"capture_id": "c", "cut": 12}],
            "search_cases": search, "inventory_cases": inventory}
        held, calls = [False], []

        @contextmanager
        def scope():
            self.assertFalse(held[0])
            held[0] = True
            try:
                yield
            finally:
                held[0] = False

        def owner_page(*, after, page_size, source_project_commit, revision_scope, projection_variant, query=None, **_):
            self.assertTrue(held[0])
            self.assertEqual(page_size, 2)
            calls.append(("owner", after))
            revision = {3: 0, 4: 1, 5: 2, 6: 3, 7: 4, 12: 4}[source_project_commit]
            revisions = list(range(1, revision + 1)) if revision_scope == "retained_history" else ([revision] if revision else [])
            keys = [["context", fixture.CONTEXT, number] for number in revisions if query is None or number != 2]
            if query == fixture.SCOPE_TOKEN:
                keys = [["context", fixture.SCOPE_CONTEXT, 1]] if projection_variant == "delegated" else []
            elif query is None and source_project_commit == 12:
                keys.append(["context", fixture.SCOPE_CONTEXT, 1])
            keys = [key for key in sorted(keys) if after is None or key > after]
            selected = keys[:page_size]
            return {"items": [{"reference": dict(zip(("kind", "identity", "revision"), key))} for key in selected],
                "has_more": len(keys) > page_size, "next_after": selected[-1] if len(keys) > page_size else None}

        def capture_page(*, source_project_commit, after, page_size, examination_limit, **_):
            self.assertTrue(held[0])
            self.assertEqual((page_size, examination_limit), (2, 2))
            calls.append(("capture", after))
            rows = [row for row in oracle["captures"] if after is None or row["capture_id"] > after[1]]
            examined = rows[:examination_limit]
            items = [{"id": "capture:" + row["capture_id"], "origin_epoch_id": fixture.EPOCH,
                "origin_epoch_state": "failed_before_checkpoint", "late_classification": "after_failed_terminal",
                "cut_relation": "no_checkpoint", "pending_state": "current_pending",
                "failed_interval_or_late_output": True, "trust_class": "custody_descriptor", "completeness": "descriptor"}
                for row in examined if row["cut"] <= source_project_commit]
            return {"items": items, "has_more": len(rows) > examination_limit,
                "next_after": ["capture", examined[-1]["capture_id"], source_project_commit] if len(rows) > examination_limit else None}

        def revision(identity, number):
            if identity == fixture.SCOPE_CONTEXT:
                return {"payload": {"notes": fixture.SCOPE_TOKEN}}
            return {"payload": {"mission_id": fixture.MISSION, "purpose": f"fixed wave owner 0000 revision {number}",
                "question": "Membership absent at this cut." if number == 2 else fixture.SHORT_QUESTION, "restricted_uses": ""}}

        store = SimpleNamespace(direct_recovery_read_scope=scope, read_owner_content_search_page=owner_page,
            read_owner_content_inventory_page=owner_page, read_owner_content_capture_page=capture_page,
            read_context_revision=revision)
        check, progress = Mock(), []
        fixture.verify_rebuilt_fixture(store, oracle, check=check, progress=progress.append)
        self.assertTrue(any(kind == "owner" and after is not None for kind, after in calls))
        self.assertTrue(any(kind == "capture" and after is not None for kind, after in calls))
        self.assertEqual(check.call_count, len(calls) + 5)
        self.assertEqual(progress.count("oracle_pages"), len(calls))
        self.assertEqual(progress.count("oracle_streams"), 100)
        self.assertEqual(progress.count("oracle_retained_reads"), 5)
        with self.assertRaises(ValueError):
            fixture.verify_rebuilt_fixture(store, {**oracle, "fixture_profile_sha256": "0" * 64})
        # The separately versioned consumer invokes that exact oracle; it is
        # neither a metadata-only check nor a rerun of independent qualification.
        from research_core.retained_rebuild_job import StopControl, StopRequested
        snapshots = []
        job = SimpleNamespace(request=request_fixture(), stop=StopControl(), diagnostics_complete=True,
            inspection=lambda *_a, **kw: snapshots.append((kw["stage"], copy.deepcopy(job.fixture_oracle_progress))))
        digest = hashlib.sha256(canonical_json_bytes(oracle)).hexdigest()
        layout = SimpleNamespace(workspace=object())
        with patch.object(evaluator_consumer, "_admit_frozen_oracle", return_value=(oracle, digest)) as admission, \
                patch.object(evaluator_consumer.WorkspaceStore, "open_sealed_read_only", return_value=store) as opened, \
                patch.object(evaluator_consumer.evaluation, "_qualify") as independent:
            evaluator_consumer.fixture_oracle(job, layout, {"fixture_oracle_sha256": digest})
            self.assertEqual(admission.call_count, 2)
            opened.assert_called_once_with(layout.workspace, expected_project_id=job.request["source"]["project_id"])
            independent.assert_not_called()
            progress = job.fixture_oracle_progress
            self.assertEqual(progress["streams"], {"completed": 100, "total": 100})
            self.assertEqual(progress["retained_reads"], {"completed": 5, "total": 5})
            self.assertEqual(progress["pages"]["limit"], 2044)
            self.assertGreater(progress["pages"]["completed"], 100)
            self.assertIsNotNone(progress["observed_unix_ns"])
            self.assertIsNotNone(progress["meaningful_unix_ns"])
            before = opened.call_count
            with self.assertRaises(contract.RebuildContractError):
                evaluator_consumer.fixture_oracle(job, layout, {"fixture_oracle_sha256": "0" * 64})
            self.assertEqual(opened.call_count, before)
            checks = [0]
            def stop_between_pages():
                checks[0] += 1
                if checks[0] == 6:
                    raise StopRequested()
            job.stop = SimpleNamespace(check=stop_between_pages)
            with self.assertRaises(StopRequested):
                evaluator_consumer.fixture_oracle(job, layout, {"fixture_oracle_sha256": digest})
            self.assertGreater(job.fixture_oracle_progress["pages"]["completed"], 0)
            self.assertLess(job.fixture_oracle_progress["streams"]["completed"], 100)
            job.stop, job.diagnostics_complete = StopControl(), True
            with patch.object(evaluator_consumer.time, "monotonic", side_effect=OSError("clock failure")), \
                    patch.object(evaluator_consumer.time, "time_ns", return_value=1.25), \
                    patch.object(store, "read_owner_content_search_page", side_effect=AssertionError("primary oracle failure")), \
                    self.assertRaisesRegex(AssertionError, "primary oracle failure"):
                evaluator_consumer.fixture_oracle(job, layout, {"fixture_oracle_sha256": digest})
            self.assertFalse(job.diagnostics_complete)
            self.assertIsNone(job.fixture_oracle_progress["elapsed_seconds"])
            self.assertIsNone(job.fixture_oracle_progress["observed_unix_ns"])

    def test_prepared_software_binding_is_exact_and_not_full_corpus_authority(self):
        release, native = "a" * 40, "b" * 64
        record = {"schema": "wc.rh_staging_retained_rebuild_software.v1", "status": "prepared",
            "release_sha": release, "native_sha256": native, "full_corpus_admitted": False}
        fixture._check_software_record(record, release, native)
        for key, value in (("status", "preparing"), ("release_sha", "c" * 40),
                           ("native_sha256", "c" * 64), ("full_corpus_admitted", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                fixture._check_software_record({**record, key: value}, release, native)

    def test_portable_report_binds_original_manifest_before_request_publication(self):
        # Exercise the creator's report/manifest boundary without recreating a
        # Store here. The detached fixture remains the real end-to-end proof.
        source = request_fixture()["source"]
        manifest = SimpleNamespace(manifest_sha256=source["manifest_sha256"],
            sqlite_sha256=source["database_sha256"], created_at=source["captured_at"],
            store=SimpleNamespace(project_id=source["project_id"], project_commit_id=source["project_commit"],
                project_root_digest=source["root_digest"], transition_head=source["transition_head_digest"],
                canonical_authority_digest=source["canonical_authority_digest"]))
        report = PortableBackupVerificationReport(
            schema_version="mathematical_research.portable_backup_verification.v1", backup_schema_version=12,
            backup_id="retained-fixture-source", manifest_sha256=manifest.manifest_sha256,
            database_sha256=manifest.sqlite_sha256, database_length=4096, source_root_identity="fixture-root",
            project_id=source["project_id"], project_commit=source["project_commit"],
            project_root_digest=source["root_digest"], transition_head=source["transition_head_digest"],
            canonical_path="canonical", canonical_sha256="a" * 64, canonical_source_commit="b" * 40,
            closure_id="fixture-closure", closure_sha256="c" * 64, cas_object_count=0, cas_total_bytes=0,
            checkpoint_id=None, checkpoint_sha256=None, checkpoint_project_commit=None,
            structural_verification_passed=True, semantic_verification_passed=True,
            read_only_tree_verified=True, capability_bearing_values_returned=False)
        self.assertFalse(hasattr(report, "manifest"))
        variants = [report, replace(report, manifest_sha256="f" * 64)]
        variants.extend(replace(report, **{field: False}) for field in (
            "structural_verification_passed", "semantic_verification_passed", "read_only_tree_verified"))
        root = Path("fixed-fixture-contract").resolve()
        for observed, profile_id in [(row, "lifecycle-v1") for row in variants]:
            with self.subTest(report=observed, profile_id=profile_id), ExitStack() as stack:
                store = Mock()
                for name, value in {
                    "_prepared_source": {}, "_admitted_filesystem": None, "_claim_fixture_root": None,
                    "_new_store": (store, object(), "6" * 64), "EvidenceCAS": object(),
                    "_context": SimpleNamespace(project_commit=4), "_backup_closure": "fixture-closure",
                    "_late_capture": (15, "capture.fixture", 16), "assert_literal_search": None,
                    "_cut": {"project_commit": 17, "current_root_digest": "4" * 64},
                    "create_bound_backup": SimpleNamespace(path=root / "original", manifest=manifest),
                    "protect_portable_backup_materialization": None, "verify_rebuilt_fixture": None,
                }.items():
                    stack.enter_context(patch.object(fixture, name, return_value=value))
                copy = stack.enter_context(patch.object(fixture.shutil, "copytree"))
                verify = stack.enter_context(patch.object(fixture, "verify_portable_backup_set", return_value=observed))
                publish = stack.enter_context(patch.object(fixture, "_durable_json"))
                if profile_id == "lifecycle-v1":
                    writes = stack.enter_context(patch.object(fixture, "_context",
                        side_effect=[SimpleNamespace(project_commit=cut) for cut in range(4, 9)]))
                    stack.enter_context(patch.object(fixture, "_cut", side_effect=[{"project_commit": 3},
                        {"project_commit": 17, "current_root_digest": "4" * 64}]))
                    stack.enter_context(patch.object(fixture, "_late_capture", return_value=(14, "capture.first", 15)))
                    captures = stack.enter_context(patch.object(fixture, "_additional_late_capture",
                        side_effect=[("capture.second", 16), ("capture.third", 17)]))
                phases, progress = [], []
                arguments = dict(job_id="1" * 32, release_sha="7" * 40, native_sha256="8" * 64,
                    filesystem_capability_file=root / "filesystem-capability.json",
                    filesystem_capability_sha256="a" * 64, phase=phases.append, progress=progress.append)
                if profile_id != "tiny-v1":
                    arguments.update(fixture_profile_id=profile_id, fixture_profile_sha256=fixture.fixture_profile_digest(profile_id))
                if observed == report:
                    result = fixture.create_fixture(root, **arguments)
                    self.assertEqual(result["request"]["source"], {**source, "backup_root": str(root / "source")})
                    self.assertEqual(publish.call_args_list[0].args[1]["source_cut"], report.project_commit)
                    self.assertEqual(publish.call_args_list[-1].args, (root / "request.json", result["request"]))
                    self.assertEqual(result["request"]["resources"], fixture.fixture_profile(profile_id)["resources"])
                    self.assertEqual(result["request"]["software"]["algorithm_id"], ALGORITHM_ID)
                    self.assertEqual("source_oracle" in phases, profile_id == "tiny-v1")
                    self.assertEqual(phases[-2:], ["final_source_oracle", "request_publication"])
                    if profile_id == "lifecycle-v1":
                        self.assertEqual(writes.call_count, 5)
                        self.assertEqual(progress, ["context_saves"] * 5)
                        self.assertEqual(captures.call_count, 2)
                        self.assertEqual([call.args[4]["question"] for call in writes.call_args_list],
                            [fixture.SHORT_QUESTION, "Membership absent at this cut.", fixture.SHORT_QUESTION, fixture.SHORT_QUESTION, ""])
                        authored = publish.call_args_list[0].args[1]
                        self.assertEqual(authored["wave_cuts"], [3, 4, 5, 6, 7])
                        self.assertEqual(authored["fixture_profile_sha256"], fixture.fixture_profile_digest(profile_id))
                        self.assertEqual(authored["empty_string_field"], "restricted_uses")
                else:
                    try:
                        fixture.create_fixture(root, **arguments)
                    except ValueError as error:
                        failure = safe_failure(error)
                    else:
                        self.fail("unverified portable source published a request")
                    publish.assert_not_called()
                    _failure(failure)
                    self.assertEqual(failure["causes"][0]["frames"][-1]["module"], fixture.__name__)
                copy.assert_called_once_with(root / "original", root / "source")
                verify.assert_called_once_with(root / "source")

    def test_safe_fixture_frames_include_runpy_but_exclude_unowned_sources(self):
        code = "def fail():\n    raise AttributeError('private scientific value')\n"
        # Match the controller's sealed pure-contract loader: exact compiled
        # source path and package context, but no __file__ global.
        contract_path = Path(contract.__file__).resolve()
        reader = {"__name__": "research_core._fixture_contract_readback", "__package__": "research_core"}
        exec(compile(contract_path.read_bytes(), str(contract_path), "exec"), reader)
        for module in (fixture, consumer, evaluator_consumer):
            for alias in (module.__name__, "__main__", "unrelated_test"):
                for filename, accepted in ((Path(module.__file__).resolve(), True),
                        (Path(__file__).resolve().parent / "unowned" / Path(module.__file__).name, False)):
                    accepted = accepted and alias != "unrelated_test"
                    with self.subTest(module=module.__name__, alias=alias, accepted=accepted):
                        namespace = {"__name__": alias}
                        exec(compile(code, str(filename), "exec"), namespace)
                        try:
                            namespace["fail"]()
                        except AttributeError as error:
                            failure = safe_failure(error)
                        retained = loads_strict_json_object(canonical_json_bytes(failure))
                        reader["_failure"](retained)
                        frames = retained["causes"][0]["frames"]
                        self.assertEqual(frames, [{"module": module.__name__, "function": "fail", "line": 2}]
                            if accepted else [])
                        encoded = canonical_json_bytes(retained).decode("utf-8")
                        self.assertNotIn("private scientific", encoded)
                        self.assertNotIn(str(filename), encoded)

    def test_literal_withdrawal_does_not_erase_retained_history(self):
        rows = fixture._search_cases(4, 5, 6)
        current = [(row["cut"], row["context_revisions"]) for row in rows
            if row["query"] == fixture.TOKEN and row["revision_scope"] == "current_at_cut"]
        retained = [(row["cut"], row["context_revisions"]) for row in rows
            if row["query"] == fixture.TOKEN and row["revision_scope"] == "retained_history"]
        self.assertEqual(current, [(3, []), (4, [1]), (5, []), (6, [3])])
        self.assertEqual(retained, [(3, []), (4, [1]), (5, [1]), (6, [1, 3])])

    def test_filesystem_binding_rejects_rehashed_or_unadmitted_capability(self):
        # Contract-only literal, not a filesystem result or provenance admission.
        body = {"schema": "rh.cas_directory_capability.v1", "backend": "linux_getdents64_seek_v1",
            "fs_type": 61267, "fsid_hex": "0" * 16, "kernel_release": "fixture-kernel",
            "source_sha256": "c" * 64, "fixture_version": 1, "result": "passed",
            "entries": 1024, "pages": 3, "reopen_checks": 2}
        value = {**body, "result_sha256": hashlib.sha256(canonical_json_bytes(body)).hexdigest()}
        digest = hashlib.sha256(canonical_json_bytes(value)).hexdigest()
        software = {"cas_verify_sha256": "c" * 64, "filesystem_capability_sha256": digest}
        fixture._check_capability_record(value, digest, software)
        for candidate, sha, admitted in (({**value, "entries": 1023}, digest, software),
                (value, "d" * 64, software), (value, digest, {**software, "cas_verify_sha256": "e" * 64})):
            with self.subTest(sha=sha), self.assertRaises(ValueError):
                fixture._check_capability_record(candidate, sha, admitted)

    def test_cli_requires_and_forwards_exact_filesystem_binding(self):
        path = Path("/fixed-job/filesystem-capability.json")
        arguments = ["--fixture-root", "/fixed-job/fixture", "--job-id", "a" * 32,
            "--release-sha", "b" * 40, "--native-sha256", "c" * 64,
            "--filesystem-capability-file", str(path), "--filesystem-capability-sha256", "d" * 64]
        with patch.object(fixture, "create_fixture", return_value={"request_sha256": "e" * 64}) as create, \
                patch.object(fixture, "_durable_json"), patch("builtins.print"):
            self.assertEqual(fixture.main(arguments), 0)
        self.assertEqual(create.call_args.kwargs["filesystem_capability_file"], path)
        self.assertEqual(create.call_args.kwargs["filesystem_capability_sha256"], "d" * 64)
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            fixture.main(arguments[:-4])
        delivered = []
        def fail_creator(*_args, phase, progress, **_kwargs):
            phase("source_initialization")
            phase("literal_history")
            progress("context_saves")
            raise RuntimeError("original creator failure")
        with patch.object(fixture, "create_fixture", side_effect=fail_creator), \
                patch("research_core.retained_rebuild_job.atomic_snapshot", side_effect=OSError("diagnostic failure")), \
                patch.object(fixture, "_durable_json", side_effect=lambda path, value: delivered.append((path, copy.deepcopy(value)))):
            self.assertEqual(fixture.main(arguments), 1)
        self.assertEqual(delivered[-1][1]["error_type"], "RuntimeError")
        self.assertEqual(delivered[-1][1]["status"], "failed")
        self.assertEqual(delivered[-1][1]["phase"], "literal_history")
        snapshots = []
        def complete_creator(*_args, phase, **_kwargs):
            phase("source_initialization")
            phase("request_publication")
            return {"request_sha256": "e" * 64}
        with patch.object(fixture, "create_fixture", side_effect=complete_creator), \
                patch("research_core.retained_rebuild_job.atomic_snapshot", side_effect=lambda path, value: snapshots.append(copy.deepcopy(value))), \
                patch.object(fixture, "_durable_json", side_effect=OSError("terminal delivery failed")), \
                self.assertRaises(OSError):
            fixture.main(arguments)
        self.assertTrue(snapshots)
        self.assertTrue(all(snapshot["status"] == "active" for snapshot in snapshots))
        with tempfile.TemporaryDirectory(prefix="rh-creator-progress-") as directory:
            retained = Path(directory) / "fixture-result.json"
            fixture._durable_json(retained, {"status": "failed"})
            clock = [10.0]
            wall = ["2026-10-08T01:00:00.000000+00:00"]
            with patch.object(fixture.time, "monotonic", side_effect=lambda: clock[0]), \
                    patch.object(fixture, "datetime", wraps=real_datetime) as utc:
                utc.now.side_effect = lambda _zone: real_datetime.fromisoformat(wall[0])
                observer = fixture._CreatorProgress(Path(directory), job_id="1" * 32,
                    release_sha="2" * 40, profile=fixture.fixture_profile("lifecycle-v1"),
                    binding={"fixture_profile_id": "lifecycle-v1",
                        "fixture_profile_sha256": fixture.fixture_profile_digest("lifecycle-v1")})
                observer.publish = Mock(wraps=observer.publish)
                observer.phase("literal_history")
                initial = loads_strict_json_object(observer.path.read_bytes())
                self.assertEqual(initial["observed_at"], "2026-10-08T01:00:00.000000Z")
                self.assertIsNone(initial["last_advance_at"])
                wall[0] = "2026-10-08T01:00:01.000000+00:00"
                observer.advance("context_saves")
                observer.advance("context_saves")
                self.assertEqual(observer.publish.call_count, 1)
                clock[0] = 11.1
                wall[0] = "2026-10-08T01:00:02.000000+00:00"
                observer.advance("context_saves")
                self.assertEqual(observer.publish.call_count, 2)
                active = loads_strict_json_object(observer.path.read_bytes())
                self.assertEqual(active["counters"]["context_saves"], {"completed": 3, "total": 5})
                self.assertEqual(active["counters"]["oracle_streams"]["total"], 100)
                self.assertEqual(active["counters"]["oracle_pages"]["limit"], 2044)
                self.assertEqual(active["observed_at"], "2026-10-08T01:00:02.000000Z")
                self.assertEqual(active["last_advance_at"], active["observed_at"])
                clock[0] = 12.0
                wall[0] = "2026-10-08T01:00:03.000000+00:00"
                observer.phase("bound_backup")
                clock[0] = 14.0
                wall[0] = "2026-10-08T01:00:04.000000+00:00"
                observer.finish("failed")
                failed = loads_strict_json_object(observer.path.read_bytes())
                self.assertEqual(failed["status"], "failed")
                self.assertEqual(failed["phase_seconds"], {"literal_history": 2.0, "bound_backup": 2.0})
                self.assertEqual(failed["elapsed_seconds"], 4.0)
                self.assertEqual(failed["observed_at"], "2026-10-08T01:00:04.000000Z")
                self.assertEqual(failed["last_advance_at"], "2026-10-08T01:00:03.000000Z")
                self.assertEqual(loads_strict_json_object(retained.read_bytes()), {"status": "failed"})
                observer.publish.side_effect = OSError("diagnostic delivery failed")
                observer.finish("failed")
                self.assertFalse(observer.value["diagnostics_complete"])
                observer.publish.side_effect = None
                clock[0] = float("nan")
                observer.finish("failed")
                unavailable = loads_strict_json_object(observer.path.read_bytes())
                self.assertIsNone(unavailable["elapsed_seconds"])
                self.assertFalse(unavailable["diagnostics_complete"])
                clock[0] = 15.0
                utc.now.side_effect = OSError("UTC clock unavailable")
                observer.finish("failed")
                unavailable = loads_strict_json_object(observer.path.read_bytes())
                self.assertIsNone(unavailable["observed_at"])
                self.assertEqual(unavailable["elapsed_seconds"], 5.0)
                self.assertEqual(unavailable["status"], "failed")
                self.assertFalse(unavailable["diagnostics_complete"])
            retained.chmod(0o600)  # Only this tiny test-owned document.

    def test_long_unicode_value_is_present_in_both_real_projection_variants(self):
        reference = {"kind": "context", "identity": fixture.CONTEXT, "revision": 1,
            "payload_sha256": "d" * 64}
        document = {"mission_id": fixture.MISSION, "purpose": fixture.TOKEN,
            "question": fixture.LONG_TEXT, "restricted_uses": ""}
        for projector in (project_root_owner_fields, project_delegated_owner_fields):
            fields = projector(reference, document)
            self.assertIn(fixture.TOKEN, fields["content"])
            self.assertIn("strasse", fields["content"].casefold())
            self.assertIn("σίσυφοσ", fields["content"].casefold())
            self.assertGreater(len(fields["content"].encode("utf-8")), 128 * 1024)
        # An empty value remains source data, not an assertion of an empty field.
        self.assertEqual(document["restricted_uses"], "")

    def test_durable_json_is_create_only(self):
        with tempfile.TemporaryDirectory(prefix="rh-fixture-contract-") as directory:
            path = Path(directory) / "request.json"
            fixture._durable_json(path, {"retained": True})
            with self.assertRaises(FileExistsError):
                fixture._durable_json(path, {"retained": False})
            self.assertEqual(loads_strict_json_object(path.read_bytes()), {"retained": True})
            # These are tiny contract-test documents, never rebuilt databases.
            path.chmod(0o600)

    @unittest.skipUnless(os.name == "posix", "closed staging fixture is POSIX-only")
    def test_empty_fixture_mount_is_exclusively_claimed(self):
        with tempfile.TemporaryDirectory(prefix="rh-fixture-contract-") as directory:
            root = Path(directory) / ("e" * 32) / "fixture"
            root.mkdir(parents=True, mode=0o700)
            fixture._claim_fixture_root(root, job_id="e" * 32, release_sha="a" * 40, native_sha256="b" * 64)
            marker = root / "fixture-creation.json"
            original = marker.read_bytes()
            with self.assertRaises(ValueError):
                fixture._claim_fixture_root(root, job_id="e" * 32, release_sha="a" * 40, native_sha256="b" * 64)
            self.assertEqual(marker.read_bytes(), original)
            marker.chmod(0o600)


class RetainedFixtureConsumerTests(unittest.TestCase):
    """Wrapper control/receipt guards; the retained lane owns the real oracle run."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="rh-fixture-consumer-contract-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.request = request_fixture()
        self.attempt = "b" * 32
        self.database = root / "target-sentinel"
        self.database.write_bytes(b"not a database; unchanged control fixture")
        self.layout = SimpleNamespace(root=root, workspace=SimpleNamespace(database=self.database))
        self.completion = {"schema": COMPLETION_SCHEMA, "job_id": self.request["job_id"],
            "request_sha256": request_digest(self.request),
            "source_manifest_sha256": self.request["source"]["manifest_sha256"],
            "source_database_sha256": self.request["source"]["database_sha256"],
            "source_commit": 17, "target_commit": 18,
            "release_sha": self.request["software"]["release_sha"],
            "native_sha256": self.request["software"]["native_sha256"],
            "format_id": self.request["software"]["format_id"],
            "projection_digest": self.request["software"]["projection_digest"],
            "index_descriptor_sha256": "c" * 64, "index_root_digest": "d" * 64,
            "database_relative_path": "workspace/workspace.sqlite3"}
        self.completion_raw = canonical_json_bytes(self.completion)
        (root / "completion.json").write_bytes(self.completion_raw)

    def test_profile_marker_oracle_and_resources_are_bound_with_legacy_tiny_readback(self):
        request = copy.deepcopy(self.request)
        profile = fixture.fixture_profile("lifecycle-v1")
        request["resources"] = profile["resources"]
        job = self.layout.root / request["job_id"]
        layout = SimpleNamespace(root=job / "state")
        request["source"]["backup_root"] = str(job / "fixture/source")
        binding = {"fixture_profile_id": "lifecycle-v1", "fixture_profile_sha256": fixture.fixture_profile_digest("lifecycle-v1")}
        marker = {"schema": "research_core.retained_rebuild_fixture_creation.v1", "job_id": request["job_id"],
            "release_sha": request["software"]["release_sha"], "native_sha256": request["software"]["native_sha256"],
            "purpose": "fixed lifecycle rehearsal only", "automatic_cleanup": False, **binding}
        oracle = {"schema": fixture.ORACLE_SCHEMA, "job_id": request["job_id"],
            "source_cut": request["source"]["project_commit"], "mission_id": fixture.MISSION,
            "context_id": fixture.CONTEXT, **binding}

        def admit(selected_request, selected_marker, selected_oracle):
            with patch.object(consumer, "_read_record", side_effect=[(selected_marker, "b" * 64), (selected_oracle, "c" * 64)]), \
                    patch.object(consumer.fixture, "_prepared_source", return_value={}), \
                    patch.object(consumer.fixture, "_admitted_filesystem"):
                return consumer._admit_fixture(selected_request, layout)

        self.assertEqual(admit(request, marker, oracle), (oracle, "c" * 64))
        with patch.object(consumer, "_read_record", side_effect=[(marker, "b" * 64), (oracle, "c" * 64)]), \
                patch.object(consumer.fixture, "_prepared_source") as prepared:
            self.assertEqual(consumer._admit_frozen_oracle(request, layout), (oracle, "c" * 64))
            prepared.assert_not_called()  # The evaluator has its own software admission.
        with patch.object(consumer, "_read_record") as read, self.assertRaises(ValueError):
            consumer._admit_frozen_oracle({**request, "source": {**request["source"], "backup_root": "/other"}}, layout)
        read.assert_not_called()
        legacy_marker = {key: value for key, value in marker.items() if key not in binding}
        legacy_oracle = {key: value for key, value in oracle.items() if key not in binding}
        legacy_request = {**request, "resources": fixture.fixture_profile("tiny-v1")["resources"]}
        self.assertEqual(admit(legacy_request, legacy_marker, legacy_oracle), (legacy_oracle, "c" * 64))
        for changed in ({**marker, "fixture_profile_sha256": "0" * 64},
                {**marker, "fixture_profile_id": "foreign-v1"},
                {key: value for key, value in marker.items() if key != "fixture_profile_id"},
                {key: value for key, value in marker.items() if key != "fixture_profile_sha256"}):
            with self.subTest(marker=changed), self.assertRaises(ValueError):
                admit(request, changed, oracle)
        for changed in ({**oracle, "fixture_profile_sha256": "0" * 64},
                {**oracle, "fixture_profile_id": "tiny-v1"}, legacy_oracle,
                {key: value for key, value in oracle.items() if key != "fixture_profile_id"},
                {key: value for key, value in oracle.items() if key != "fixture_profile_sha256"}):
            with self.subTest(oracle=changed), self.assertRaises(ValueError):
                admit(request, marker, changed)
        with self.assertRaises(ValueError):
            admit({**request, "resources": {**request["resources"], "workers": 3}}, marker, oracle)
        # Launch eligibility does not forbid inspecting a correctly retained
        # historical profile after the creator admission policy changes.
        scale = "breadth-small-v1"
        scale_binding = {"fixture_profile_id": scale, "fixture_profile_sha256": fixture.fixture_profile_digest(scale)}
        self.assertEqual(admit({**request, "resources": fixture.fixture_profile(scale)["resources"]},
            {**marker, **scale_binding}, {**oracle, **scale_binding})[0], {**oracle, **scale_binding})

    def result(self, status="complete"):
        return {"schema": RESULT_SCHEMA, "job_id": self.request["job_id"], "attempt_id": self.attempt,
            "request_sha256": request_digest(self.request), "action": "qualify", "status": status,
            "checkpoint": {"owner": "verification", "sequence": 4, "phase": "qualified" if status == "complete" else "qualification",
                "completed_units": 8, "completed_bytes": None, "verified": True},
            "built": True, "sealed": True, "qualified": status == "complete",
            "completion_sha256": hashlib.sha256(self.completion_raw).hexdigest(),
            "qualification_sha256": "e" * 64 if status == "complete" else None,
            "diagnostics_complete": False, "measurements": unavailable_measurements(),
            "failure": safe_failure(ValueError("private scientific failure")) if status == "failed" else None}

    def run_wrapper(self, result, *, oracle_error=None, stop_at=None, delivery_error=False, changed_record=False):
        recorded = {**result, "attempt_id": "f" * 32} if changed_record else result
        core_bytes = canonical_json_bytes(recorded)
        (self.layout.root / "result.json").write_bytes(core_bytes)
        original_target = self.database.read_bytes()
        observed = []
        seal_calls = 0

        def execute(action, _request, _root, attempt, *, stop):
            self.assertEqual((action, attempt), ("qualify", self.attempt))
            self.control = stop
            if stop_at == "handoff":
                stop.request()
            return result

        @contextmanager
        def held(_layout, _request, stop):
            self.assertIs(stop, self.control)
            yield

        def oracle(store, value, *, check):
            observed.append("oracle")
            self.assertIs(store, opened)
            if stop_at == "oracle":
                self.control.request()
            check()
            if oracle_error is not None:
                raise oracle_error

        def verify_seal(_layout):
            nonlocal seal_calls
            seal_calls += 1
            if seal_calls == 2 and stop_at == "final_seal":
                self.control.request()

        opened = object()
        with patch.object(consumer, "_admit_job", return_value=(self.request, self.layout)), \
                patch.object(consumer, "_admit_fixture", return_value=({"literal": True}, "a" * 64)), \
                patch.object(consumer, "execute", execute), \
                patch.object(consumer, "held_attempt", held), \
                patch.object(consumer, "verify_sealed", side_effect=verify_seal) as seal, \
                patch.object(consumer.WorkspaceStore, "open_sealed_read_only", return_value=opened) as opening, \
                patch.object(consumer.fixture, "verify_rebuilt_fixture", oracle):
            if delivery_error:
                with patch.object(consumer, "atomic_snapshot", side_effect=OSError("private delivery failure")):
                    returned, tool, delivered = consumer.qualify_fixture(Path("request"), self.layout.root, self.attempt)
            else:
                returned, tool, delivered = consumer.qualify_fixture(Path("request"), self.layout.root, self.attempt)
        self.assertEqual((self.layout.root / "result.json").read_bytes(), core_bytes)
        self.assertEqual(self.database.read_bytes(), original_target)
        self.assertEqual(returned, result)
        return tool, delivered, opening, seal, observed

    def test_independent_failure_stop_and_tool_success_remain_distinct(self):
        for status in ("failed", "stopped", "complete"):
            with self.subTest(status=status):
                # Separate exact attempt evidence; never replace an earlier one.
                self.attempt = {"failed": "b", "stopped": "c", "complete": "d"}[status] * 32
                tool, delivered, opening, seal, observed = self.run_wrapper(self.result(status))
                self.assertTrue(delivered)
                self.assertEqual(tool["status"], "complete" if status == "complete" else "not_run")
                self.assertIsNone(tool["failure"])
                if status == "complete":
                    opening.assert_called_once_with(self.layout.workspace,
                        expected_project_id=self.request["source"]["project_id"])
                    self.assertEqual(seal.call_count, 2)
                    self.assertEqual(observed, ["oracle"])
                    self.assertEqual(tool["phase"], "complete")
                else:
                    opening.assert_not_called()
                    self.assertEqual(observed, [])
                retained = self.layout.root / "fixture-tool-attempts" / (self.attempt + ".json")
                self.assertEqual(loads_strict_json_object(retained.read_bytes()), tool)
        self.assertEqual(len(list((self.layout.root / "fixture-tool-attempts").iterdir())), 3)

    def test_consumer_failure_stop_mismatch_and_delivery_never_promote_core_result(self):
        scenarios = (("handoff", None, False, False, "stopped"),
                     ("oracle", None, False, False, "stopped"),
                     ("final_seal", None, False, False, "stopped"),
                     (None, AssertionError("private oracle mismatch"), False, False, "failed"),
                     (None, None, False, True, "failed"),
                     (None, None, True, False, "complete"))
        for ordinal, (stop, error, delivery, mismatch, expected) in enumerate(scenarios):
            self.attempt = str(ordinal + 1) * 32
            with self.subTest(ordinal=ordinal):
                tool, delivered, opening, _, observed = self.run_wrapper(self.result(), oracle_error=error,
                    stop_at=stop, delivery_error=delivery, changed_record=mismatch)
                self.assertEqual(tool["status"], expected)
                self.assertEqual(delivered, not delivery)
                self.assertNotIn("private", canonical_json_bytes(tool).decode())
                if stop == "handoff" or mismatch:
                    opening.assert_not_called()
                    self.assertFalse(observed)
                if error is not None:
                    self.assertEqual(tool["failure"]["category"], "operation_error")

    def test_exact_attempt_and_retained_request_are_required(self):
        result = self.result()
        for candidate in ({**result, "attempt_id": "f" * 32},
                          {**result, "request_sha256": "f" * 64}, {**result, "action": "build"}):
            with self.assertRaises(ValueError):
                consumer._qualified(candidate, self.request, self.attempt)
        self.run_wrapper(result)
        with patch.object(consumer, "_admit_job", return_value=(self.request, self.layout)), \
                patch.object(consumer, "execute") as execute:
            with self.assertRaisesRegex(ValueError, "already retained"):
                consumer.qualify_fixture(Path("request"), self.layout.root, self.attempt)
            execute.assert_not_called()
        with patch.object(consumer, "read_request", return_value=self.request), \
                patch.object(consumer, "_read_record") as read:
            with self.assertRaisesRegex(ValueError, "fixed retained job"):
                consumer._admit_job(Path("request"), self.layout.root, self.attempt)
            read.assert_not_called()
        job = self.layout.root / self.request["job_id"]
        request = {**self.request, "source": {**self.request["source"], "backup_root": str(job / "fixture/source")}}
        marker = {"schema": "research_core.retained_rebuild_fixture_creation.v1", "job_id": request["job_id"],
            "release_sha": request["software"]["release_sha"], "native_sha256": request["software"]["native_sha256"],
            "purpose": "fixed lifecycle rehearsal only", "automatic_cleanup": False}
        oracle = {"schema": fixture.ORACLE_SCHEMA, "job_id": request["job_id"], "source_cut": 17,
            "mission_id": fixture.MISSION, "context_id": fixture.CONTEXT}
        for key, invalid in (("job_id", "f" * 32), ("source_cut", 18), ("context_id", "context.foreign")):
            with self.subTest(key=key), \
                    patch.object(consumer, "_read_record", side_effect=[(marker, "b" * 64),
                        ({**oracle, key: invalid}, "c" * 64)]), \
                    patch.object(consumer.fixture, "_prepared_source", return_value={}), \
                    patch.object(consumer.fixture, "_admitted_filesystem"), \
                    patch.object(consumer.JobLayout, "open") as opening:
                with self.assertRaisesRegex(ValueError, "oracle differs"):
                    consumer._admit_fixture(request, SimpleNamespace(root=job / "state"))
                opening.assert_not_called()

    def test_failed_retained_success_delivery_cannot_publish_latest_complete(self):
        publish = consumer.atomic_snapshot
        def failure(path, value):
            if path.parent.name == "fixture-tool-attempts" and value["status"] == "complete":
                raise OSError("retained terminal publication unavailable")
            publish(path, value)
        with patch.object(consumer, "atomic_snapshot", failure):
            tool, delivered, _, _, _ = self.run_wrapper(self.result())
        self.assertEqual(tool["status"], "complete")  # In-memory oracle outcome only.
        self.assertFalse(delivered)
        latest = loads_strict_json_object((self.layout.root / "fixture-tool-result.json").read_bytes())
        self.assertNotEqual(latest["status"], "complete")

    def test_frozen_oracle_failure_is_retained_before_native_execution(self):
        with patch.object(consumer, "_admit_job", return_value=(self.request, self.layout)), \
                patch.object(consumer, "_admit_fixture", side_effect=ValueError("private changed oracle")), \
                patch.object(consumer, "execute") as execute:
            result, tool, delivered = consumer.qualify_fixture(Path("request"), self.layout.root, self.attempt)
        self.assertIsNone(result)
        self.assertTrue(delivered)
        self.assertEqual((tool["status"], tool["phase"]), ("failed", "independent_qualification"))
        self.assertIsNone(tool["oracle_sha256"])
        self.assertNotIn("private", canonical_json_bytes(tool).decode())
        execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
