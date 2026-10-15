"""Graph-only evaluator admission and routing guards; run on RH staging.

Native doubles here do not qualify cache behavior or two-library linking.
Those are explicit loaded-native scopes required by the admission receipt.
"""
from copy import deepcopy
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from research_core import retained_rebuild_evaluation as evaluation
from research_core import retained_rebuild_graph_reader as reader
from research_core.native_store import admitted_library
from research_core.owner_content_projection import projection_profile_digest
from research_core.retained_rebuild_contract import (
    EVALUATION_GRAPH_BINDING_SCHEMA, RebuildContractError, evaluation_binding_digest,
    request_digest, validate_evaluation_binding,
)
from test_retained_rebuild_evaluation import completed_fixture, digest


def graph_fixture():
    request, descriptor, completion, binding = completed_fixture()
    request["software"]["projection_digest"] = projection_profile_digest()
    completion.update(request_sha256=request_digest(request), projection_digest=projection_profile_digest())
    binding.update(request_sha256=request_digest(request), completion_sha256=digest(completion))
    selected = {"release_sha": "2" * 40, "native_sha256": "3" * 64,
                "software_receipt_sha256": "4" * 64, "qualification_sha256": "5" * 64}
    binding = {**binding, "schema": EVALUATION_GRAPH_BINDING_SCHEMA, "graph_reader": selected}
    receipt = {"schema": reader.QUALIFICATION_SCHEMA, "status": "passed",
        "reader_release_sha": selected["release_sha"], "reader_native_sha256": selected["native_sha256"],
        "reader_software_receipt_sha256": selected["software_receipt_sha256"],
        "builder_native_sha256": binding["native_sha256"], "format_id": binding["format_id"],
        "algorithm_id": request["software"]["algorithm_id"], "projection_digest": projection_profile_digest(),
        "projection_profile_digest": descriptor["projection_profile_digest"], "graph_probe_contract": reader.GRAPH_CONTRACT,
        "scopes": {name: True for name in reader.QUALIFICATION_SCOPES},
        "tests": {"unit": "rh-graph-reader-qual.service", "invocation_id": "6" * 32, "result_sha256": "7" * 64,
                  "status": "passed", "exit_code": 0, "process_free": True}}
    return request, descriptor, completion, binding, receipt


class GraphReaderTests(unittest.TestCase):
    def test_v2_is_qualify_only_and_does_not_relabel_original_native(self):
        _request, descriptor, completion, binding, _receipt = graph_fixture()
        self.assertEqual(validate_evaluation_binding(binding), binding)
        self.assertNotEqual(binding["native_sha256"], binding["graph_reader"]["native_sha256"])
        owner = SimpleNamespace(state={"built": True, "completion": completion,
            "components": {"closure": {"descriptor": descriptor}}}, connection=object())
        bridge = SimpleNamespace(profile_digest=descriptor["projection_profile_digest"], library_sha256=binding["native_sha256"])
        with patch.object(evaluation, "bridge_for", return_value=bridge):
            evaluation._bind_target(owner, binding)
            bridge.library_sha256 = binding["graph_reader"]["native_sha256"]
            with self.assertRaises(RebuildContractError):
                evaluation._bind_target(owner, binding)
        for changed in ({**binding, "action": "evaluation-inspect"}, {**binding, "action": "build"},
                {**binding, "schema": "research_core.retained_rebuild_evaluation.v1"},
                {**binding, "graph_reader": {**binding["graph_reader"], "path": "/unbound/library"}},
                {key: value for key, value in binding.items() if key != "graph_reader"}):
            with self.assertRaises(RebuildContractError):
                validate_evaluation_binding(changed)
        changed = deepcopy(binding)
        changed["graph_reader"]["native_sha256"] = "0" * 64
        self.assertNotEqual(evaluation_binding_digest(binding), evaluation_binding_digest(changed))

    def test_qualification_requires_exact_scopes_and_process_free_passing_evidence(self):
        *_rest, receipt = graph_fixture()
        self.assertEqual(reader.validate_graph_reader_qualification(receipt), receipt)
        changes = [{**receipt, "status": "running"}, {**receipt, "graph_probe_contract": "unqualified.v1"}]
        changes += [{**receipt, "scopes": {**receipt["scopes"], scope: False}} for scope in reader.QUALIFICATION_SCOPES]
        changes += [{**receipt, "tests": {**receipt["tests"], key: value}}
                    for key, value in (("status", "running"), ("exit_code", 1), ("exit_code", False),
                                       ("process_free", False), ("result_sha256", "invalid"))]
        for changed in changes:
            with self.subTest(changed=changed), self.assertRaises(RebuildContractError):
                reader.validate_graph_reader_qualification(changed)

    def test_fixed_prepared_reader_admission_binds_both_artifacts_and_receipts(self):
        request, _descriptor, _completion, binding, receipt = graph_fixture()
        selected = binding["graph_reader"]
        software = {"schema": "wc.rh_staging_retained_rebuild_software.v1", "status": "prepared",
            "release_sha": selected["release_sha"], "native_sha256": selected["native_sha256"],
            "capabilities": {name: request["software"][name] for name in ("format_id", "algorithm_id", "projection_digest")}}
        with tempfile.TemporaryDirectory() as directory:
            prepared = Path(directory) / "software"
            module = prepared / binding["evaluator_release_sha"] / "tree" / "systems" / "mathematical_research" / "packages" / "research_core" / "research_core" / "retained_rebuild_graph_reader.py"
            module.parent.mkdir(parents=True)
            module.touch()
            def control(path, **_kwargs):
                return ((software, selected["software_receipt_sha256"]) if path.name == "software.json"
                        else (receipt, selected["qualification_sha256"]))
            with patch.object(reader, "__file__", str(module)), \
                    patch.object(reader, "_plain", return_value=SimpleNamespace(st_uid=0, st_mode=0o100444)), \
                    patch.object(evaluation, "_read_control", side_effect=control):
                library, admitted = reader.admit_graph_reader(binding, request)
                self.assertEqual(library, prepared / selected["release_sha"] / "librh_index_engine_prototype.so")
                self.assertEqual(admitted, receipt)
                for owner, field in ((software, "native_sha256"), (software, "release_sha"),
                        (receipt, "builder_native_sha256"), (receipt, "reader_native_sha256"),
                        (receipt, "reader_software_receipt_sha256"), (receipt, "projection_digest")):
                    original = owner[field]
                    owner[field] = "0" * len(original)
                    with self.subTest(field=field), self.assertRaises(RebuildContractError):
                        reader.admit_graph_reader(binding, request)
                    owner[field] = original

    def test_graph_connection_is_immutable_and_separate_without_environment_changes(self):
        request, descriptor, _completion, binding, receipt = graph_fixture()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "workspace.sqlite3"
            with sqlite3.connect(database) as writer:
                writer.execute("CREATE TABLE retained(value TEXT)")
                writer.execute("INSERT INTO retained VALUES('original')")
            before = database.read_bytes()
            layout = SimpleNamespace(workspace=SimpleNamespace(database=database, root=Path(directory)))
            bridge = SimpleNamespace(library_sha256=binding["graph_reader"]["native_sha256"],
                profile_digest=descriptor["projection_profile_digest"], call=Mock(return_value={"probe": True}))
            def loaded(connection, **_kwargs):
                bridge.connection = connection
                return bridge
            with patch.object(reader, "admit_graph_reader", return_value=(Path(directory) / "reader.so", receipt)), \
                    patch.object(reader, "NativeConnection", side_effect=loaded) as native, \
                    patch.object(evaluation, "_bind_files"):
                graph = reader.GraphReader(layout, request, binding, descriptor)
                self.addCleanup(graph.close)
                self.assertEqual(native.call_args.kwargs["library_binding"],
                                 (str(Path(directory) / "reader.so"), binding["graph_reader"]["native_sha256"]))
                self.assertTrue(graph.connection.in_transaction)
                self.assertEqual(graph.audit_graph_probe({"op": "audit_graph_roots"}), {"probe": True})
                with self.assertRaises(ValueError):
                    graph.audit_graph_probe({"op": "apply_delta"})
                with self.assertRaises(sqlite3.OperationalError):
                    graph.connection.execute("DELETE FROM retained")
                graph.connection.execute("PRAGMA query_only=OFF")
                with self.assertRaises(sqlite3.OperationalError):
                    graph.connection.execute("DELETE FROM retained")  # URI mode=ro remains authoritative.
                with self.assertRaises(RebuildContractError):
                    graph.guard()
                self.assertEqual(database.read_bytes(), before)

    def test_explicit_library_admission_preserves_environment_and_rejects_other_bytes(self):
        import hashlib
        import os
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "reader.so"
            library.write_bytes(b"literal sealed library fixture")
            library.chmod(0o444)
            expected = hashlib.sha256(library.read_bytes()).hexdigest()
            try:
                with patch.dict(os.environ, {"RH_NATIVE_INDEX_LIBRARY": "/original/library", "RH_NATIVE_INDEX_SHA256": "a" * 64}):
                    self.assertEqual(admitted_library(binding=(str(library), expected)), (library, expected))
                    self.assertEqual(os.environ["RH_NATIVE_INDEX_LIBRARY"], "/original/library")
                    self.assertEqual(os.environ["RH_NATIVE_INDEX_SHA256"], "a" * 64)
                    with self.assertRaises(ValueError):
                        admitted_library(binding=(str(library), "b" * 64))
            finally:
                library.chmod(0o644)
