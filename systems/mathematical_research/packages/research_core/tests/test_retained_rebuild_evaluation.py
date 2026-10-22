"""Small evaluator binding/lifecycle guards; execution belongs to RH staging.

Native construction, actual privileged custody and public-reader semantics have
their separate loaded/runtime fixtures. These tests do not manufacture those
claims from control doubles.
"""
from contextlib import ExitStack, nullcontext
import hashlib
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from research_core import retained_rebuild_evaluation as evaluation
from research_core import retained_rebuild_qualification as qualification
from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.retained_rebuild_contract import (
    COMPLETION_SCHEMA, EVALUATION_BINDING_SCHEMA, RebuildContractError,
    evaluation_binding_digest, request_digest, validate_evaluation_binding,
    validate_evaluation_result,
)
from research_core.retained_rebuild_job import RetainedJob, StopControl, initial_state
from research_core.workspace_paths import WorkspacePaths
from test_retained_rebuild_job import request_fixture


def digest(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def original_bridge(binding, descriptor, *, runtime_format=None):
    from research_core.native_store import LEGACY_FORMAT_ID
    runtime_format = binding["format_id"] if runtime_format is None else runtime_format
    return SimpleNamespace(format_id=runtime_format,
        profile_digest=descriptor["projection_profile_digest"] if runtime_format == binding["format_id"] else "0" * 64,
        legacy_profile_digest=descriptor["projection_profile_digest"] if binding["format_id"] == LEGACY_FORMAT_ID else "1" * 64,
        library_sha256=binding["native_sha256"],
        profile_digest_for_format=Mock(side_effect=AssertionError("ordinary Store admission is not retained admission")))


def completed_fixture():
    request = request_fixture()
    descriptor = {"contract_version": 1, "prototype": "rhx-index-v1",
                  "projection_profile_digest": "b" * 64, "generation": 1, "root_digest": "c" * 64}
    completion = {"schema": COMPLETION_SCHEMA, "job_id": request["job_id"], "request_sha256": request_digest(request),
        "source_manifest_sha256": request["source"]["manifest_sha256"],
        "source_database_sha256": request["source"]["database_sha256"], "source_commit": 17, "target_commit": 18,
        "release_sha": request["software"]["release_sha"], "native_sha256": request["software"]["native_sha256"],
        "format_id": request["software"]["format_id"], "projection_digest": request["software"]["projection_digest"],
        "index_descriptor_sha256": digest(descriptor), "index_root_digest": descriptor["root_digest"],
        "database_relative_path": "workspace/workspace.sqlite3"}
    binding = {"schema": EVALUATION_BINDING_SCHEMA, "evaluation_id": "d" * 32, "action": "evaluation-qualify",
        "job_id": request["job_id"], "request_sha256": request_digest(request), "completion_sha256": digest(completion),
        "index_descriptor_sha256": digest(descriptor), "native_sha256": request["software"]["native_sha256"],
        "format_id": request["software"]["format_id"], "target_root_identity": [1, 2],
        "target_file_identity": [1, 3, 0o100444, 1, 4096, 4, 5], "evaluator_release_sha": "e" * 40,
        "evaluator_contract_sha256": "f" * 64, "filesystem_capability_sha256": digest({})}
    return request, descriptor, completion, binding


class RetainedEvaluationTests(unittest.TestCase):
    def test_target_profile_follows_exact_completed_format_not_runtime_default(self):
        from research_core.native_store import FORMAT_ID, LEGACY_FORMAT_ID
        for selected_format, runtime_format in ((LEGACY_FORMAT_ID, LEGACY_FORMAT_ID),
                (LEGACY_FORMAT_ID, FORMAT_ID), (FORMAT_ID, FORMAT_ID)):
            with self.subTest(format_id=selected_format, runtime_format=runtime_format):
                request, descriptor, completion, binding = completed_fixture()
                request["software"]["format_id"] = selected_format
                completion.update(format_id=selected_format, request_sha256=request_digest(request))
                binding.update(format_id=selected_format, request_sha256=request_digest(request),
                    completion_sha256=digest(completion))
                owner = SimpleNamespace(state={"built": True, "completion": completion,
                    "components": {"closure": {"descriptor": descriptor}}}, connection=object())
                bridge = original_bridge(binding, descriptor, runtime_format=runtime_format)
                with patch.object(evaluation, "bridge_for", return_value=bridge):
                    evaluation._bind_target(owner, binding)
                    bridge.profile_digest_for_format.assert_not_called()
                    with self.assertRaisesRegex(RebuildContractError, "format or physical profile"):
                        evaluation._bind_target(owner, {**binding, "format_id": "unknown-format"})
                    if runtime_format == selected_format:
                        bridge.profile_digest = "0" * 64
                    else:
                        bridge.legacy_profile_digest = "0" * 64
                    with self.assertRaisesRegex(RebuildContractError, "format or physical profile"):
                        evaluation._bind_target(owner, binding)
        with self.assertRaises(RebuildContractError):
            evaluation._retained_profile_for_format(SimpleNamespace(format_id=LEGACY_FORMAT_ID,
                profile_digest="b" * 64), FORMAT_ID)

    def test_binding_keeps_builder_native_and_evaluator_identity_distinct(self):
        request, descriptor, completion, binding = completed_fixture()
        self.assertNotEqual(binding["evaluator_release_sha"], completion["release_sha"])
        self.assertNotEqual(binding["filesystem_capability_sha256"], request["software"]["filesystem_capability_sha256"])
        self.assertEqual(validate_evaluation_binding(binding), binding)
        owner = SimpleNamespace(state={"built": True, "completion": completion,
            "components": {"closure": {"descriptor": descriptor}}}, connection=object())
        bridge = original_bridge(binding, descriptor)
        with patch.object(evaluation, "bridge_for", return_value=bridge):
            evaluation._bind_target(owner, binding)
            for key in ("completion_sha256", "index_descriptor_sha256", "native_sha256"):
                with self.subTest(key=key), self.assertRaises(RebuildContractError):
                    evaluation._bind_target(owner, {**binding, key: "0" * 64})
        for key, value in (("action", "build"), ("target_file_identity", [1, 3, 0o100644, 1, 4096, 4, 5]),
                           ("target_file_identity", [1, 3, 0o100444, 2, 4096, 4, 5]), ("extra", True)):
            with self.subTest(key=key, value=value), self.assertRaises(RebuildContractError):
                validate_evaluation_binding({**binding, key: value})
        oracle = {**binding, "action": "evaluation-fixture-oracle", "fixture_oracle_sha256": "1" * 64}
        self.assertEqual(validate_evaluation_binding(oracle), oracle)
        for changed in ({**oracle, "fixture_oracle_sha256": "not-a-digest"},
                {key: value for key, value in oracle.items() if key != "fixture_oracle_sha256"},
                {**oracle, "action": "evaluation-inspect"}):
            with self.assertRaises(RebuildContractError):
                validate_evaluation_binding(changed)

    def test_qualifier_resume_binds_evaluator_without_rewriting_build_capability(self):
        from research_core import retained_rebuild_source, retained_rebuild_graph_verify, retained_rebuild_cas_verify
        request, descriptor, completion, binding = completed_fixture()
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            paths = WorkspacePaths.from_root(workspace)
            source = sqlite3.connect(root / "source.sqlite3", isolation_level=None)
            target = sqlite3.connect(paths.database, isolation_level=None)
            verifier_path = root / "verification.sqlite3"
            for connection in (source, target):
                stack.callback(connection.close)
                connection.row_factory = sqlite3.Row
                connection.execute("CREATE TABLE retained(value INTEGER)")
                connection.execute("BEGIN")
                connection.execute("PRAGMA query_only=ON")
            for owner, name in ((qualification, "RetainedVerifier"), (retained_rebuild_source, "SourceExtractor"),
                                (retained_rebuild_graph_verify, "RetainedGraphVerifier")):
                stack.enter_context(patch.object(owner, name))
            stack.enter_context(patch.object(qualification.RetainedQualification, "_guard"))
            stack.enter_context(patch.object(qualification.RetainedQualification, "_bind_completion"))
            index = SimpleNamespace(connection=target, descriptor=descriptor,
                profile_digest=descriptor["projection_profile_digest"],
                bridge=SimpleNamespace(profile_digest=descriptor["projection_profile_digest"], library_sha256=binding["native_sha256"]))
            original = {"request_sha256": binding["request_sha256"], "completion_sha256": binding["completion_sha256"],
                "target_descriptor": descriptor, "project_id": request["source"]["project_id"], "source_cut": 17,
                "target_cut": 18, "target_root_identity": paths.root_identity, "extraction_closure_sha256": "1" * 64,
                "filesystem_capability_sha256": request["software"]["filesystem_capability_sha256"]}
            def opened(db, selected, graph_reader=None):
                return qualification.RetainedQualification.open(source, target, db, index=index, binding=original,
                    source_binding=request["source"], completion=completion, introduction={}, manifest=object(),
                    target_root=workspace, hash_step=Mock(), frozen_extraction=object(), cas_capability={}, evaluation=selected,
                    graph_reader=graph_reader)
            verifier = sqlite3.connect(verifier_path, isolation_level=None)
            verifier.row_factory = sqlite3.Row
            verifier.execute("BEGIN")
            first = opened(verifier, binding)
            first._save({**first._state(), "units": 7})
            with patch.object(retained_rebuild_cas_verify, "CasCoverageVerifier") as cas:
                first._cas()
                self.assertEqual(cas.call_args.kwargs["binding"]["filesystem_capability_sha256"], digest({}))
            self.assertEqual(first.binding["filesystem_capability_sha256"], request["software"]["filesystem_capability_sha256"])
            verifier.execute("COMMIT")
            verifier.close()
            verifier = sqlite3.connect(verifier_path, isolation_level=None)
            stack.callback(verifier.close)
            verifier.row_factory = sqlite3.Row
            verifier.execute("BEGIN")
            self.assertEqual(opened(verifier, binding)._state()["units"], 7)

            # A newly admitted native graph reader cannot silently adopt the
            # original evaluator's durable verification work.
            from research_core.retained_rebuild_graph_reader import GraphReader
            from research_core.retained_rebuild_contract import EVALUATION_GRAPH_BINDING_SCHEMA
            selected = {**binding, "schema": EVALUATION_GRAPH_BINDING_SCHEMA,
                "graph_reader": {"release_sha": "1" * 40, "native_sha256": "2" * 64,
                                 "software_receipt_sha256": "3" * 64, "qualification_sha256": "4" * 64}}
            graph = GraphReader.__new__(GraphReader)
            graph.binding, graph.descriptor = selected, descriptor
            graph.library_sha256, graph.profile_digest = "2" * 64, index.bridge.profile_digest
            with self.assertRaises(qualification.QualificationError):
                opened(verifier, selected, graph)
            self.assertEqual(opened(verifier, binding)._state()["units"], 7)
            # A fresh verifier records the new binding and still accepts only
            # that exact reader after commit/reopen, without touching the target.
            alternate_path = root / "graph-verifier.sqlite3"
            alternate = sqlite3.connect(alternate_path, isolation_level=None)
            alternate.row_factory = sqlite3.Row
            alternate.execute("BEGIN")
            current = opened(alternate, selected, graph)
            current._save({**current._state(), "units": 9})
            alternate.execute("COMMIT")
            alternate.close()
            alternate = sqlite3.connect(alternate_path, isolation_level=None)
            stack.callback(alternate.close)
            alternate.row_factory = sqlite3.Row
            alternate.execute("BEGIN")
            self.assertEqual(opened(alternate, selected, graph)._state()["units"], 9)
            changed = {**selected, "graph_reader": {**selected["graph_reader"], "qualification_sha256": "0" * 64}}
            graph.binding = changed
            with self.assertRaises(qualification.QualificationError):
                opened(alternate, changed, graph)
            graph.binding = selected
            self.assertEqual(opened(alternate, selected, graph)._state()["units"], 9)
            with self.assertRaises(qualification.QualificationError):
                opened(verifier, {**binding, "evaluator_release_sha": "0" * 40})
            self.assertEqual(opened(verifier, binding)._state()["units"], 7)

    def test_public_inspection_is_separate_and_preserves_original_bytes(self):
        request, descriptor, completion, binding = completed_fixture()
        binding["action"] = "evaluation-inspect"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            workspace, state = root / "workspace", root / "evaluation-state"
            workspace.mkdir()
            state.mkdir()
            (state / "work").mkdir()
            database = workspace / "workspace.sqlite3"
            connection = sqlite3.connect(database, isolation_level=None)
            connection.execute("BEGIN")
            RetainedJob.initialize(connection, request)
            durable = {**initial_state(), "built": True, "completion": completion, "phase": "built",
                       "components": {"closure": {"descriptor": descriptor}}}
            connection.execute("UPDATE rhx_rebuild_job SET state_json=?", (canonical_json_bytes(durable).decode(),))
            connection.execute("COMMIT")
            connection.close()
            before = database.read_bytes()
            original_result = root / "result.json"
            original_result.write_bytes(b"original build result")
            layout = SimpleNamespace(workspace=SimpleNamespace(root=workspace, database=database),
                                     require_disk_headroom=Mock())
            bridge = original_bridge(binding, descriptor)
            store = SimpleNamespace(read_metadata=Mock(return_value={"project_id": request["source"]["project_id"],
                "current_project_commit": 18, "canonical_authority_digest": request["source"]["canonical_authority_digest"]}))
            stack.enter_context(patch.object(evaluation, "_admit", return_value=(request, layout, state, binding, {})))
            stack.enter_context(patch.object(evaluation, "open_target", side_effect=lambda *_a, **_k:
                sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True, isolation_level=None)))
            stack.enter_context(patch.object(evaluation, "bridge_for", return_value=bridge))
            stack.enter_context(patch.object(evaluation, "_bind_files"))
            stack.enter_context(patch.object(evaluation, "verify_sealed"))
            lease = stack.enter_context(patch.object(evaluation, "acquire_kernel_lease", return_value=nullcontext()))
            opener = stack.enter_context(patch.object(evaluation.WorkspaceStore, "open_sealed_read_only", return_value=store))
            qualifier = stack.enter_context(patch.object(evaluation, "_qualify"))
            result = evaluation.execute("evaluation-inspect", root / "request.json", root / "state", root / "evaluation", "a" * 32)
            self.assertEqual(validate_evaluation_result(result), result)
            self.assertEqual(result["status"], "complete")
            self.assertTrue(result["inspection_complete"])
            self.assertFalse(result["qualification_complete"])
            self.assertIsNone(result["core"])
            self.assertEqual(result["evaluation_binding_sha256"], evaluation_binding_digest(binding))
            opener.assert_called_once()
            store.read_metadata.assert_called_once()
            qualifier.assert_not_called()
            self.assertEqual(lease.call_args.args[0], state / "attempt.lock")
            self.assertEqual(database.read_bytes(), before)
            self.assertEqual(original_result.read_bytes(), b"original build result")
            saved = loads_strict_json_object((state / "result.json").read_bytes())
            self.assertEqual(saved, result)
            with self.assertRaises(RebuildContractError):
                evaluation.execute("evaluation-inspect", root / "request.json", root / "state", root / "evaluation", "a" * 32)
            self.assertEqual((state / "result.json").read_bytes(), canonical_json_bytes(saved))
            stop = StopControl()
            stop.request()
            result = evaluation.execute("evaluation-inspect", root / "request.json", root / "state", root / "evaluation", "b" * 32, stop=stop)
            self.assertEqual(result["status"], "stopped")
            self.assertFalse(result["inspection_complete"])
            self.assertEqual(opener.call_count, 1)
            with self.assertRaises(RebuildContractError):
                validate_evaluation_result({**result, "qualification_complete": True})
            # Same retained output, later fixed consumer, and distinct outcome;
            # no audit or builder state update is smuggled into this action.
            binding.update(action="evaluation-fixture-oracle", fixture_oracle_sha256="2" * 64)
            oracle_calls = []
            def fixed_oracle(job, actual_layout, selected_binding):
                oracle_calls.append(selected_binding["fixture_oracle_sha256"])
                self.assertIs(actual_layout, layout)
                job.fixture_oracle_progress = {"oracle_sha256": "2" * 64,
                    "pages": {"completed": 103, "limit": 2044},
                    "streams": {"completed": 100, "total": 100},
                    "retained_reads": {"completed": 5, "total": 5},
                    "elapsed_seconds": 0.25, "observed_unix_ns": 100, "meaningful_unix_ns": 99}
                job.inspection("progress", "active", stage="tool_oracle")
            checked = evaluation.execute("evaluation-fixture-oracle", root / "request.json", root / "state",
                root / "evaluation", "c" * 32, fixture_oracle=fixed_oracle)
            self.assertEqual(validate_evaluation_result(checked), checked)
            self.assertEqual(oracle_calls, ["2" * 64])
            self.assertTrue(checked["fixture_oracle_complete"])
            self.assertFalse(checked["inspection_complete"])
            self.assertFalse(checked["qualification_complete"])
            self.assertIsNone(checked["core"])
            qualifier.assert_not_called()
            self.assertEqual(database.read_bytes(), before)
            self.assertEqual(original_result.read_bytes(), b"original build result")
            self.assertEqual(loads_strict_json_object((state / "attempt-results" / ("c" * 32 + ".json")).read_bytes()), checked)
            for changed in ({**checked, "inspection_complete": True}, {**checked, "qualification_complete": True},
                    {**checked, "fixture_oracle_complete": False}, {**checked, "fixture_oracle": None},
                    {**checked, "fixture_oracle": {**checked["fixture_oracle"], "streams": {"completed": 99, "total": 100}}}):
                with self.assertRaises(RebuildContractError):
                    validate_evaluation_result(changed)
            stopped = evaluation.execute("evaluation-fixture-oracle", root / "request.json", root / "state",
                root / "evaluation", "d" * 32, fixture_oracle=fixed_oracle, stop=stop)
            self.assertEqual(stopped["status"], "stopped")
            self.assertFalse(stopped["fixture_oracle_complete"])
            self.assertEqual(oracle_calls, ["2" * 64])
            def failed_oracle(*_):
                raise AssertionError("private fixture mismatch")
            failed = evaluation.execute("evaluation-fixture-oracle", root / "request.json", root / "state",
                root / "evaluation", "e" * 32, fixture_oracle=failed_oracle)
            self.assertEqual(failed["status"], "failed")
            self.assertFalse(failed["fixture_oracle_complete"])
            self.assertNotIn("private fixture mismatch", canonical_json_bytes(failed).decode())

    def test_admission_failure_has_no_evaluation_or_target_effect(self):
        with patch.object(evaluation, "_admit", side_effect=RebuildContractError("binding mismatch")), \
                patch.object(evaluation, "open_target") as target, \
                patch.object(evaluation, "acquire_kernel_lease") as lease:
            with self.assertRaises(RebuildContractError):
                evaluation.execute("evaluation-qualify", Path("request"), Path("state"), Path("evaluation"), "a" * 32)
            target.assert_not_called()
            lease.assert_not_called()
        with patch.object(evaluation, "_admit") as admitted:
            for action, callback in (("evaluation-fixture-oracle", None), ("evaluation-inspect", Mock())):
                with self.assertRaises(RebuildContractError):
                    evaluation.execute(action, Path("request"), Path("state"), Path("evaluation"), "a" * 32,
                        fixture_oracle=callback)
            admitted.assert_not_called()

    def test_qualification_uses_separate_workspace_and_bound_result(self):
        request, descriptor, completion, binding = completed_fixture()
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            state = root / "evaluation-state"
            (state / "work").mkdir(parents=True)
            database = root / "workspace.sqlite3"
            connection = sqlite3.connect(database, isolation_level=None)
            connection.execute("BEGIN")
            RetainedJob.initialize(connection, request)
            durable = {**initial_state(), "built": True, "completion": completion, "phase": "built",
                       "components": {"closure": {"descriptor": descriptor}}}
            connection.execute("UPDATE rhx_rebuild_job SET state_json=?", (canonical_json_bytes(durable).decode(),))
            connection.execute("COMMIT")
            connection.close()
            before = database.read_bytes()
            layout = SimpleNamespace(workspace=SimpleNamespace(root=root, database=database),
                                     work=root / "original-work", require_disk_headroom=Mock())
            bridge = original_bridge(binding, descriptor)
            stack.enter_context(patch.object(evaluation, "_admit", return_value=(request, layout, state, binding, {})))
            stack.enter_context(patch.object(evaluation, "open_target", side_effect=lambda *_a, **_k:
                sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True, isolation_level=None)))
            stack.enter_context(patch.object(evaluation, "bridge_for", return_value=bridge))
            stack.enter_context(patch.object(evaluation, "_bind_files"))
            stack.enter_context(patch.object(evaluation, "acquire_kernel_lease", return_value=nullcontext()))
            def qualified(job, actual_layout, **kwargs):
                self.assertIs(actual_layout, layout)
                self.assertEqual(kwargs, {"evaluation": binding,
                    "verification_path": state / "work" / "verification.sqlite3", "filesystem_capability": {}})
                self.assertEqual(job.request, request)
                self.assertFalse(job.state["qualified"])
                job.state = {**job.state, "qualified": True, "phase": "qualified"}
                job.qualification_sha256 = "1" * 64
            qualifier = stack.enter_context(patch.object(evaluation, "_qualify", side_effect=qualified))
            result = evaluation.execute("evaluation-qualify", root / "request.json", root / "state", root / "evaluation", "a" * 32)
            self.assertEqual(validate_evaluation_result(result), result)
            self.assertTrue(result["qualification_complete"])
            self.assertFalse(result["inspection_complete"])
            self.assertTrue(result["core"]["qualified"])
            self.assertEqual(result["core"]["action"], "qualify")
            self.assertEqual(database.read_bytes(), before)
            self.assertFalse(layout.work.exists())
            saved = loads_strict_json_object((state / "result.json").read_bytes())
            self.assertEqual(saved, result)
            stop = StopControl()
            def stop_after_qualification(*args, **kwargs):
                qualified(*args, **kwargs)
                stop.request()
            qualifier.side_effect = stop_after_qualification
            stopped = evaluation.execute("evaluation-qualify", root / "request.json", root / "state", root / "evaluation", "b" * 32, stop=stop)
            self.assertEqual(stopped["status"], "stopped")
            self.assertTrue(stopped["core"]["qualified"])
            self.assertFalse(stopped["qualification_complete"])
            with self.assertRaises(RebuildContractError):
                validate_evaluation_result({**stopped, "qualification_complete": True})
            # The extra reader is selected only by a fresh v2 qualification;
            # primary target/Store admission above still uses the original bridge.
            from research_core import retained_rebuild_graph_reader
            from research_core.retained_rebuild_contract import EVALUATION_GRAPH_BINDING_SCHEMA
            binding.update(schema=EVALUATION_GRAPH_BINDING_SCHEMA,
                graph_reader={"release_sha": "1" * 40, "native_sha256": "2" * 64,
                              "software_receipt_sha256": "3" * 64, "qualification_sha256": "4" * 64})
            graph = Mock()
            def graph_qualified(job, actual_layout, **kwargs):
                self.assertIs(kwargs.pop("graph_reader"), graph)
                qualified(job, actual_layout, **kwargs)
            qualifier.side_effect = graph_qualified
            with patch.object(retained_rebuild_graph_reader, "GraphReader", return_value=graph) as graph_open:
                checked = evaluation.execute("evaluation-qualify", root / "request.json", root / "state",
                    root / "evaluation", "c" * 32)
            self.assertTrue(checked["qualification_complete"])
            self.assertEqual(checked["evaluation_binding_sha256"], evaluation_binding_digest(binding))
            graph_open.assert_called_once_with(layout, request, binding, descriptor)
            graph.close.assert_called_once()
            self.assertEqual(database.read_bytes(), before)
