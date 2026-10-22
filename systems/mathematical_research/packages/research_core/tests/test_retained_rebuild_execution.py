"""Compatible Python repair guards; runtime execution belongs to RH staging.

Small real SQLite checkpoints exercise retained state. Explicit custody/software
doubles do not qualify privileged deployment, native compatibility or scale.
"""
from __future__ import annotations

from contextlib import ExitStack, nullcontext
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from research_core import retained_rebuild_contract as contract
from research_core import retained_rebuild as command
from research_core import retained_rebuild_evaluation as evaluation
from research_core import retained_rebuild_execution as execution
from research_core.json_support import canonical_json_bytes
from research_core.owner_content_projection import projection_profile_digest
from research_core.retained_rebuild_job import RetainedJob, StopControl
from test_retained_rebuild_evaluation import completed_fixture
from test_retained_rebuild_job import request_fixture


def digest(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def root_owned_plain(path, *, directory=False):
    """Model only root UID; use the real path/type/link/mode and file identity."""
    from research_core.retained_rebuild_runtime import _plain

    entry = _plain(path, directory=directory)
    return SimpleNamespace(**{name: getattr(entry, name) for name in (
        "st_dev", "st_ino", "st_mode", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")}, st_uid=0)


def execution_binding(request, state, *, attempt="b" * 32, action="resume"):
    software = request["software"]
    return {
        "schema": "research_core.retained_rebuild_execution.v1",
        "job_id": request["job_id"], "request_sha256": contract.request_digest(request),
        "attempt_id": attempt, "action": action, "original_release_sha": software["release_sha"],
        "executor": {"release_sha": "c" * 40, "software_receipt_sha256": "d" * 64,
                     "contract_sha256": "e" * 64},
        "compatibility": {**{name: software[name] for name in (
            "native_sha256", "format_id", "algorithm_id", "projection_digest", "filesystem_capability_sha256")},
            "contract_version": 1, "recovery_version": 1},
        "checkpoint": {"sequence": state["sequence"], "state_sha256": digest(state)},
        "target": {"state_identity": [1, 2], "workspace_identity": [1, 3], "database_identity": [1, 4]},
        "qualification": {"release_sha": "c" * 40, "evidence_sha256": "f" * 64},
    }


class RetainedExecutionTests(unittest.TestCase):
    def _fixture(self, *, attempt="b" * 32, action="resume"):
        temporary = tempfile.TemporaryDirectory(prefix="rh-execution-guard-")
        self.addCleanup(temporary.cleanup)
        request = request_fixture()
        request["software"]["projection_digest"] = projection_profile_digest()
        custody = Path(temporary.name).resolve() / request["job_id"]
        root = custody / "state"
        workspace = root / "workspace"
        workspace.mkdir(parents=True)
        (custody / "executions").mkdir()
        request_path = custody / "request.json"
        request_path.write_bytes(canonical_json_bytes(request))
        database = workspace / "workspace.sqlite3"
        connection = sqlite3.connect(database, isolation_level=None)
        self.addCleanup(connection.close)
        connection.execute("BEGIN")
        RetainedJob.initialize(connection, request)
        connection.execute("CREATE TABLE preserved(value TEXT)")
        connection.execute("INSERT INTO preserved VALUES('retained computed work')")
        connection.execute("COMMIT")
        job = RetainedJob(connection, request, job_root=root, attempt_id=attempt,
                          action=action, stop=StopControl())
        layout = SimpleNamespace(root=root, workspace=SimpleNamespace(root=workspace, database=database))
        binding = execution_binding(request, job.state, attempt=attempt, action=action)
        binding["target"] = {key: [path.stat().st_dev, path.stat().st_ino] for key, path in (
            ("state_identity", root), ("workspace_identity", workspace), ("database_identity", database))}
        binding_path = custody / "executions" / (attempt + ".json")
        binding_path.write_bytes(canonical_json_bytes(binding))
        return SimpleNamespace(request=request, request_path=request_path, root=root, custody=custody,
            database=database, connection=connection, job=job, layout=layout,
            binding=binding, binding_path=binding_path)

    def _prepare(self, fixture):
        # This helper qualifies request/path/checkpoint behavior, not privileged
        # preparation. Actual software admission has its own focused test below.
        fixture.request_path.chmod(0o444)
        fixture.binding_path.chmod(0o444)
        tree = fixture.custody / "software" / fixture.binding["executor"]["release_sha"] / "tree"
        with patch.object(execution, "_prepared_tree", return_value=tree), \
                patch.object(execution, "_plain", side_effect=root_owned_plain), \
                patch.object(execution, "_admit_software"):
            return execution.prepare_execution(fixture.request, fixture.request_path, fixture.root,
                fixture.job.attempt_id, fixture.job.action, fixture.binding_path)

    def test_execution_receipt_is_closed_and_not_an_action_or_compatibility_override(self):
        from research_core.retained_rebuild_job import initial_state

        binding = execution_binding(request_fixture(), initial_state())
        self.assertEqual(contract.validate_execution_binding(binding), binding)
        invalid = []
        for key in binding:
            changed = deepcopy(binding)
            changed.pop(key)
            invalid.append(changed)
        for key, value in (("extra", True), ("action", "build"), ("action", "qualify"),
                           ("attempt_id", "not-an-attempt"), ("request_sha256", "not-a-digest")):
            invalid.append({**binding, key: value})
        for section, key, value in (
            ("executor", "extra", True), ("executor", "release_sha", "bad"),
            ("executor", "software_receipt_sha256", "bad"),
            ("compatibility", "extra", True), ("compatibility", "contract_version", 2),
            ("compatibility", "recovery_version", 2), ("compatibility", "recovery_version", True),
            ("checkpoint", "sequence", -1), ("checkpoint", "sequence", True),
            ("checkpoint", "state_sha256", "bad"), ("checkpoint", "extra", True),
            ("target", "database_identity", [1]), ("target", "state_identity", [1, -1]),
            ("target", "workspace_identity", [True, 2]), ("target", "extra", True),
            ("qualification", "evidence_sha256", "bad"), ("qualification", "extra", True),
            ("qualification", "release_sha", "0" * 40),
        ):
            changed = deepcopy(binding)
            changed[section][key] = value
            invalid.append(changed)
        for changed in invalid:
            with self.subTest(changed=changed), self.assertRaises(contract.RebuildContractError):
                contract.validate_execution_binding(changed)

    def test_completion_preserves_legacy_shape_and_closes_optional_execution_provenance(self):
        request, _descriptor, legacy, _evaluation = completed_fixture()
        legacy_bytes = canonical_json_bytes(legacy)
        self.assertEqual(contract.validate_completion(legacy), legacy)
        self.assertNotIn("execution", contract.validate_completion(legacy))
        provenance = {"attempt_id": "b" * 32, "release_sha": "c" * 40, "binding_sha256": "d" * 64}
        completed = {**legacy, "execution": provenance}
        self.assertEqual(contract.validate_completion(completed), completed)
        self.assertEqual(completed["release_sha"], request["software"]["release_sha"])
        self.assertEqual(canonical_json_bytes(legacy), legacy_bytes)
        self.assertNotEqual(digest(completed), digest(legacy))
        invalid = [None, {}, {**provenance, "extra": True}, {**provenance, "attempt_id": "bad"},
                   {**provenance, "release_sha": "bad"}, {**provenance, "binding_sha256": "bad"}]
        for item in invalid:
            with self.subTest(execution=item), self.assertRaises(contract.RebuildContractError):
                contract.validate_completion({**legacy, "execution": item})

    def test_evaluator_binds_full_completion_including_actual_executor_provenance(self):
        _request, descriptor, legacy, binding = completed_fixture()
        completion = {**legacy, "execution": {"attempt_id": "b" * 32,
            "release_sha": "c" * 40, "binding_sha256": "d" * 64}}
        contract.validate_completion(completion)
        owner = SimpleNamespace(state={"built": True, "completion": completion,
            "components": {"closure": {"descriptor": descriptor}}}, connection=object())
        bridge = SimpleNamespace(profile_digest=descriptor["projection_profile_digest"],
                                 format_id=binding["format_id"],
                                 library_sha256=binding["native_sha256"])
        with patch.object(evaluation, "bridge_for", return_value=bridge):
            with self.assertRaises(contract.RebuildContractError):
                evaluation._bind_target(owner, binding)  # Legacy digest omitted execution.
            exact = {**binding, "completion_sha256": digest(completion)}
            evaluation._bind_target(owner, exact)
            owner.state["completion"] = {**completion, "execution": {
                **completion["execution"], "binding_sha256": "e" * 64}}
            with self.assertRaises(contract.RebuildContractError):
                evaluation._bind_target(owner, exact)

    def test_changed_prepared_tree_cannot_omit_receipt_or_borrow_plain_source_mode(self):
        request = request_fixture()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            changed = root / ("c" * 40) / "tree"
            original = root / request["software"]["release_sha"] / "tree"
            receipt = root / "execution.json"
            with patch.object(execution, "_prepared_tree", return_value=changed):
                with self.assertRaises(contract.RebuildContractError):
                    execution.require_execution_binding(request, None)
                self.assertEqual(execution.require_execution_binding(request, receipt), changed)
            with patch.object(execution, "_prepared_tree", return_value=original):
                self.assertEqual(execution.require_execution_binding(request, None), original)
            with patch.object(execution, "_prepared_tree", return_value=None):
                self.assertIsNone(execution.require_execution_binding(request, None))
                with self.assertRaises(contract.RebuildContractError):
                    execution.require_execution_binding(request, receipt)

    def test_execution_cannot_relabel_source_native_format_or_recovery_contract(self):
        from research_core.retained_rebuild_job import initial_state

        request = request_fixture()
        binding = execution_binding(request, initial_state())
        execution._bind_request(binding, request)
        for key in ("job_id", "request_sha256", "original_release_sha"):
            changed = deepcopy(binding)
            changed[key] = "0" * len(changed[key])
            with self.subTest(identity=key), self.assertRaises(contract.RebuildContractError):
                execution._bind_request(changed, request)
        for key in ("native_sha256", "format_id", "algorithm_id", "projection_digest", "filesystem_capability_sha256"):
            changed = deepcopy(binding)
            changed["compatibility"][key] = "other-format" if key in {"format_id", "algorithm_id"} else "0" * 64
            contract.validate_execution_binding(changed)
            with self.subTest(compatibility=key), self.assertRaises(contract.RebuildContractError):
                execution._bind_request(changed, request)
        changed_request = deepcopy(request)
        changed_request["source"]["database_sha256"] = "0" * 64
        with self.assertRaises(contract.RebuildContractError):
            execution._bind_request(binding, changed_request)

    @unittest.skipUnless(os.name == "posix", "native Linux custody checks")
    def test_controls_require_root_custody_readonly_file_and_protected_parent(self):
        fixture = self._fixture()
        fixture.binding_path.chmod(0o444)
        with patch.object(execution, "_plain", side_effect=root_owned_plain):
            value, actual_digest = execution._read_control(fixture.binding_path)
            self.assertEqual(value, fixture.binding)
            self.assertEqual(actual_digest, digest(fixture.binding))
            execution._root_directory(fixture.custody)
            fixture.binding_path.chmod(0o644)
            with self.assertRaises(contract.RebuildContractError):
                execution._read_control(fixture.binding_path)
            fixture.binding_path.chmod(0o444)
            fixture.custody.chmod(0o777)
            try:
                with self.assertRaises(contract.RebuildContractError):
                    execution._root_directory(fixture.custody)
            finally:
                fixture.custody.chmod(0o700)
        foreign = root_owned_plain(fixture.binding_path)
        foreign.st_uid = 1000
        with patch.object(execution, "_plain", return_value=foreign), \
                patch.object(execution.os, "open") as opened:
            with self.assertRaises(contract.RebuildContractError):
                execution._read_control(fixture.binding_path)
            opened.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "native Linux prepared-tree custody")
    def test_prepared_software_binds_actual_contract_bytes_release_and_receipt(self):
        fixture = self._fixture()
        binding = deepcopy(fixture.binding)
        tree = fixture.custody / "software" / binding["executor"]["release_sha"] / "tree"
        module = tree / "systems/mathematical_research/packages/research_core/research_core/retained_rebuild_execution.py"
        module.parent.mkdir(parents=True)
        module.write_bytes(b"# inert prepared-tree custody fixture\n")
        contract_file = module.with_name("retained_rebuild_contract.py")
        contract_file.write_bytes(b"# exact admitted contract fixture\n")
        binding["executor"]["contract_sha256"] = hashlib.sha256(contract_file.read_bytes()).hexdigest()
        compatible = binding["compatibility"]
        software = {"schema": "wc.rh_staging_retained_rebuild_software.v1", "status": "prepared",
            "release_sha": binding["executor"]["release_sha"], "contract_sha256": binding["executor"]["contract_sha256"],
            "native_sha256": compatible["native_sha256"],
            "filesystem_capability_sha256": compatible["filesystem_capability_sha256"],
            "capabilities": {name: compatible[name] for name in (
                "contract_version", "recovery_version", "format_id", "algorithm_id", "projection_digest")}}
        receipt = tree.parent / "software.json"
        receipt.write_bytes(canonical_json_bytes(software))
        binding["executor"]["software_receipt_sha256"] = digest(software)
        with patch.object(execution, "__file__", str(module)), \
                patch.object(execution, "_plain", side_effect=root_owned_plain):
            execution._admit_software(tree, binding)
            with self.assertRaises(contract.RebuildContractError):
                execution._admit_software(tree, {**binding, "executor": {
                    **binding["executor"], "release_sha": "0" * 40}})
            with self.assertRaises(contract.RebuildContractError):
                execution._admit_software(tree, {**binding, "executor": {
                    **binding["executor"], "software_receipt_sha256": "0" * 64}})
            # A repaired Python executor may retain the old immutable request
            # and exact old native artifact. This does not grant its successor
            # native permission to construct the legacy profile.
            from research_core.native_store import FORMAT_ID, LEGACY_FORMAT_ID
            self.assertEqual(compatible["format_id"], LEGACY_FORMAT_ID)
            software["capabilities"].update(format_id=FORMAT_ID,
                construction_format_ids=[LEGACY_FORMAT_ID, FORMAT_ID])
            receipt.write_bytes(canonical_json_bytes(software))
            binding["executor"]["software_receipt_sha256"] = digest(software)
            execution._admit_software(tree, binding)
            for supported in ([FORMAT_ID], [LEGACY_FORMAT_ID, "unknown-format"]):
                software["capabilities"]["construction_format_ids"] = supported
                receipt.write_bytes(canonical_json_bytes(software))
                binding["executor"]["software_receipt_sha256"] = digest(software)
                with self.assertRaisesRegex(contract.RebuildContractError, "construct the admitted format"):
                    execution._admit_software(tree, binding)
            software["capabilities"]["construction_format_ids"] = [LEGACY_FORMAT_ID, FORMAT_ID]
            receipt.write_bytes(canonical_json_bytes(software))
            binding["executor"]["software_receipt_sha256"] = digest(software)
            contract_file.write_bytes(b"# unadmitted replacement bytes\n")
            with self.assertRaises(contract.RebuildContractError):
                execution._admit_software(tree, binding)

    @unittest.skipUnless(os.name == "posix", "root UID is doubled; Linux file custody is real")
    def test_checkpoint_or_incarnation_mismatch_preserves_database_and_readbacks(self):
        fixture = self._fixture()
        prepared = self._prepare(fixture)
        before = fixture.database.read_bytes()
        # A committed changed cursor cannot be hidden by keeping a stale Python
        # job.state or by presenting an otherwise authentic preparation token.
        changed = {**fixture.job.state, "sequence": 1}
        fixture.connection.execute("UPDATE rhx_rebuild_job SET state_json=?", (canonical_json_bytes(changed).decode(),))
        changed_bytes = fixture.database.read_bytes()
        self.assertNotEqual(changed_bytes, before)
        with self.assertRaises(contract.RebuildContractError) as caught:
            execution.bind_execution(fixture.job, fixture.layout, prepared)
        self.assertEqual(caught.exception.rebuild_operation, "retained_checkpoint")
        self.assertEqual(fixture.database.read_bytes(), changed_bytes)
        self.assertFalse(hasattr(fixture.job, "_retained_execution"))
        fixture.connection.execute("UPDATE rhx_rebuild_job SET state_json=?", (canonical_json_bytes(fixture.job.state).decode(),))
        # Admission must recheck all three incarnations, not only database bytes.
        for key in ("state_identity", "workspace_identity", "database_identity"):
            bad = deepcopy(fixture.binding)
            bad["target"][key][1] += 1
            with patch.object(execution, "_read_binding", return_value=(bad, digest(bad))), \
                    patch.object(execution, "_prepared_tree", return_value=fixture.custody / "tree"), \
                    patch.object(execution, "_admit_software"):
                with self.subTest(identity=key), self.assertRaises(contract.RebuildContractError):
                    execution.prepare_execution(fixture.request, fixture.request_path, fixture.root,
                        fixture.job.attempt_id, "resume", fixture.binding_path)
        self.assertEqual(fixture.connection.execute("SELECT value FROM preserved").fetchone()[0], "retained computed work")
        self.assertFalse((fixture.root / "progress.json").exists())
        self.assertFalse((fixture.root / "result.json").exists())
        self.assertFalse((fixture.root / "attempt-progress").exists())

    @unittest.skipUnless(os.name == "posix", "root UID is doubled; Linux file custody is real")
    def test_publication_accepts_only_issued_job_bound_token(self):
        fixture = self._fixture()
        prepared = self._prepare(fixture)
        expected = {"attempt_id": fixture.job.attempt_id, "release_sha": fixture.binding["executor"]["release_sha"],
                    "binding_sha256": digest(fixture.binding)}
        for forged in (expected, SimpleNamespace(prepared=prepared, job=fixture.job, _issuer=object())):
            fixture.job._retained_execution = forged
            with self.assertRaises(contract.RebuildContractError):
                execution.completion_execution(fixture.job)
        del fixture.job._retained_execution
        fake_preparation = execution.PreparedExecution(fixture.binding, digest(fixture.binding), fixture.root, object())
        with self.assertRaises(contract.RebuildContractError):
            execution.bind_execution(fixture.job, fixture.layout, fake_preparation)
        execution.bind_execution(fixture.job, fixture.layout, prepared)
        self.assertEqual(execution.completion_execution(fixture.job), expected)
        other = RetainedJob(fixture.connection, fixture.request, job_root=fixture.root,
            attempt_id=fixture.job.attempt_id, action="resume", stop=StopControl())
        other._retained_execution = fixture.job._retained_execution
        with self.assertRaises(contract.RebuildContractError):
            execution.completion_execution(other)
        prepared.binding["qualification"]["evidence_sha256"] = "0" * 64
        with self.assertRaises(contract.RebuildContractError):
            execution.completion_execution(fixture.job)
        with self.assertRaises(contract.RebuildContractError):
            execution.bind_execution(fixture.job, fixture.layout, prepared)

    @unittest.skipUnless(os.name == "posix", "root UID is doubled; Linux file custody is real")
    def test_execute_rejects_changed_checkpoint_before_progress_result_or_build(self):
        fixture = self._fixture()
        prepared = self._prepare(fixture)
        changed = {**fixture.job.state, "sequence": 1}
        fixture.connection.execute("UPDATE rhx_rebuild_job SET state_json=?", (canonical_json_bytes(changed).decode(),))
        fixture.layout.require_disk_headroom = Mock()
        progress, result = fixture.root / "progress.json", fixture.root / "result.json"
        progress.write_bytes(b"retained previous progress")
        result.write_bytes(b"retained previous terminal result")
        before = fixture.database.read_bytes()
        with ExitStack() as stack:
            stack.enter_context(patch.object(execution, "require_execution_binding"))
            stack.enter_context(patch.object(execution, "prepare_execution", return_value=prepared))
            opened_layout = stack.enter_context(patch.object(command.JobLayout, "open", return_value=fixture.layout))
            stack.enter_context(patch.object(command, "held_attempt", return_value=nullcontext()))
            opened_target = stack.enter_context(patch.object(command, "open_target", return_value=fixture.connection))
            emit = stack.enter_context(patch.object(command.RetainedJob, "emit"))
            write_result = stack.enter_context(patch.object(command.RetainedJob, "result"))
            build = stack.enter_context(patch.object(command, "_build"))
            seal = stack.enter_context(patch.object(command, "seal_target"))
            with self.assertRaises(contract.RebuildContractError) as caught:
                command.execute("resume", fixture.request_path, fixture.root, fixture.job.attempt_id,
                                execution_binding=fixture.binding_path)
            self.assertEqual(caught.exception.rebuild_operation, "retained_checkpoint")
            opened_layout.assert_called_once_with(fixture.root, fixture.request, create=False)
            opened_target.assert_called_once_with(fixture.layout, fixture.request, create=False, read_only=False)
            for effect in (emit, write_result, build, seal):
                effect.assert_not_called()
        self.assertEqual(fixture.database.read_bytes(), before)
        self.assertEqual(progress.read_bytes(), b"retained previous progress")
        self.assertEqual(result.read_bytes(), b"retained previous terminal result")
        self.assertFalse((fixture.root / "attempt-progress").exists())
        with self.assertRaises(sqlite3.ProgrammingError):
            fixture.connection.execute("SELECT 1")  # Failed admission still closed its handle.

    @unittest.skipUnless(os.name == "posix", "root UID is doubled; Linux file custody is real")
    def test_later_seal_requires_fresh_attempt_and_current_checkpoint_binding(self):
        fixture = self._fixture()
        prepared = self._prepare(fixture)
        execution.bind_execution(fixture.job, fixture.layout, prepared)
        publisher = execution.completion_execution(fixture.job)
        _request, descriptor, completion, _binding = completed_fixture()
        completion.update(request_sha256=contract.request_digest(fixture.request),
                          projection_digest=fixture.request["software"]["projection_digest"], execution=publisher)
        built = {**fixture.job.state, "sequence": 1, "phase": "built", "built": True,
                 "completion": completion, "components": {"closure": {"descriptor": descriptor}}}
        fixture.connection.execute("UPDATE rhx_rebuild_job SET state_json=?", (canonical_json_bytes(built).decode(),))
        seal = RetainedJob(fixture.connection, fixture.request, job_root=fixture.root,
                          attempt_id="a" * 32, action="seal", stop=StopControl())
        with self.assertRaises(contract.RebuildContractError):
            execution.bind_execution(seal, fixture.layout, prepared)
        fresh = deepcopy(fixture.binding)
        fresh.update(attempt_id=seal.attempt_id, action="seal", checkpoint={"sequence": 1, "state_sha256": digest(built)})
        fresh_path = fixture.custody / "executions" / (seal.attempt_id + ".json")
        fresh_path.write_bytes(canonical_json_bytes(fresh))
        next_fixture = SimpleNamespace(**{**vars(fixture), "job": seal, "binding": fresh, "binding_path": fresh_path})
        execution.bind_execution(seal, fixture.layout, self._prepare(next_fixture))
        with self.assertRaises(contract.RebuildContractError):
            execution.completion_execution(seal)  # Seal cannot claim publication.
        self.assertEqual(seal.state["completion"]["execution"], publisher)
        with patch.object(execution, "_plain", side_effect=root_owned_plain):
            execution.verify_completion_execution(completion, fixture.request, fixture.root)
        self.assertEqual(fixture.request_path.read_bytes(), canonical_json_bytes(fixture.request))
