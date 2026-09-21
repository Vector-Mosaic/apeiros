from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch


REPO_ROOT = Path(__file__).resolve().parents[5]
SCRIPT = REPO_ROOT / "scripts" / "tools" / "rh_mission.py"
SPEC = importlib.util.spec_from_file_location("rh_mission_initialization_tool", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)

REQUEST_SCHEMA = "mathematical_research.mission_scientific_context_initialization_request.v1"
RESULT_SCHEMA = "mathematical_research.mission_scientific_context_initialization_owner_result.v1"
VERB = "owner-initialize-scientific-context"


class ScientificContextInitializationCliTests(unittest.TestCase):
    """Adapter contracts only; Core atomicity and native Host closure are separate."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.request_path = self.root / "initialization-request.json"
        self.arguments = SimpleNamespace(request=str(self.request_path))
        self.options = {
            "workspace_root": str(self.root),
            "project_id": TOOL.DOT6_PROJECT_ID,
            "mission_id": TOOL.DOT6_MISSION_ID,
            "format": "json",
        }
        self.cut = {
            "project_commit": 12,
            "current_root_digest": "b" * 64,
            "transition_head_digest": "c" * 64,
            "canonical_authority_digest": "d" * 64,
        }
        self.runtime_request = {
            "schema_version": TOOL.STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION_V3,
            "operation": "runtime",
            "mission_id": TOOL.DOT6_MISSION_ID,
            "workspace_root": str(self.root),
            "exchange_database": str(self.root / "migration-exchange.sqlite3"),
            "target_release_sha": "a" * 40,
            "target_schema_version": 12,
            "target_backup_manifest_sha256": "e" * 64,
            "target_logical_sha256": "f" * 64,
            "target_project_commit": self.cut["project_commit"],
            "target_root_digest": self.cut["current_root_digest"],
            "target_transition_head": self.cut["transition_head_digest"],
            "canonical_authority_digest": self.cut["canonical_authority_digest"],
        }
        self.request = {
            "schema_version": REQUEST_SCHEMA,
            "operation": "validate",
            "project_id": TOOL.DOT6_PROJECT_ID,
            "mission_id": TOOL.DOT6_MISSION_ID,
            "workspace_root": str(self.root),
            "target_release_sha": "a" * 40,
            "runtime_request": self.runtime_request,
            "expected_mission_revision": 7,
            "expected_mission_payload_sha256": "1" * 64,
            "expected_canonical_authority_digest": "d" * 64,
            "expected_store_cut": self.cut,
            # Deliberately opaque here: scientific document admission belongs to Core.
            "context_document": {"context_id": "context.initial", "purpose": "Reviewed source qualifications."},
        }
        self.initialization = {
            "context_id": "context.initial",
            "project_commit": 13,
            "current_root_digest": "2" * 64,
            "transition_head_digest": "3" * 64,
            "canonical_authority_digest": "d" * 64,
        }
        self.post_metadata = {
            "lifecycle": "quiesced",
            "current_writer_epoch": None,
            "current_project_commit": self.initialization["project_commit"],
            "current_root_digest": self.initialization["current_root_digest"],
            "transition_head_digest": self.initialization["transition_head_digest"],
            "canonical_authority_digest": self.initialization["canonical_authority_digest"],
        }
        self.connection = Mock(name="immutable_connection")
        self.store = Mock(name="store")
        self.store._metadata.return_value = {"current_project_commit": self.cut["project_commit"]}
        self.interface = Mock(name="interface")
        self.interface.initialize_scientific_context_from_owner.return_value = self.initialization
        self.principal = object()
        self.release = self._patch("_read_owner_release_commit", return_value="a" * 40)
        self.store_type = self._patch("WorkspaceStore", return_value=self.store)
        self.standalone = self._patch("_require_standalone_sqlite")
        self.immutable = self._patch("open_immutable_snapshot_connection", return_value=self.connection)
        self.digest = self._patch("_logical_database_digest", return_value="f" * 64)
        self.attestation = self._patch("attest_current_principal", return_value=self.principal)
        self.journal_mode = self._patch("_sqlite_journal_mode", return_value="delete")
        self.runtime_open = self._patch("_run_owner_open_store_root6_runtime")
        self.runtime_facts = self._patch(
            "_store_root6_runtime_facts", return_value=(self.post_metadata, "4" * 64),
        )
        interface_open = patch.object(TOOL.MissionInterface, "open", return_value=self.interface)
        self.interface_open = interface_open.start()
        self.addCleanup(interface_open.stop)

    def _patch(self, name: str, **kwargs: object) -> Mock:
        patcher = patch.object(TOOL, name, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def _invoke(self, request: dict[str, object] | None = None) -> dict[str, object]:
        self.request_path.write_text(json.dumps(self.request if request is None else request), encoding="utf-8")
        return dict(TOOL._run_owner_scientific_context_initialization(self.arguments, self.options))

    def _scientific_kwargs(self) -> dict[str, object]:
        return {
            "expected_mission_revision": 7,
            "expected_mission_payload_sha256": "1" * 64,
            "expected_canonical_authority_digest": "d" * 64,
            "expected_store_cut": self.cut,
            "context_document": self.request["context_document"],
        }

    def _assert_no_runtime_write(self) -> None:
        self.runtime_open.assert_not_called()
        self.interface_open.assert_not_called()
        self.interface.initialize_scientific_context_from_owner.assert_not_called()
        self.runtime_facts.assert_not_called()

    def test_validation_uses_one_immutable_snapshot_and_never_opens_wal(self) -> None:
        self.store.verify_integrity.side_effect = AssertionError(
            "unchanged prepared image must not repeat its full integrity audit"
        )
        order = Mock()
        order.attach_mock(self.store.validate_scientific_context_initialization, "preflight")
        order.attach_mock(self.digest, "digest")
        result = self._invoke()
        paths = TOOL.WorkspacePaths(self.root)
        self.standalone.assert_called_once_with(paths.database, location="scientific initialization target")
        self.immutable.assert_called_once_with(paths.database)
        self.connection.execute.assert_called_once_with("BEGIN")
        self.store.verify_integrity.assert_not_called()
        self.digest.assert_called_once_with(self.connection)
        self.assertEqual([item[0] for item in order.mock_calls], ["preflight", "digest"])
        self.store.validate_scientific_context_initialization.assert_called_once_with(
            mission_id=TOOL.DOT6_MISSION_ID,
            expected_head_revision=7,
            expected_head_payload_digest="1" * 64,
            context_document=self.request["context_document"],
            expected_store_cut=self.cut,
            expected_canonical_authority_digest="d" * 64,
            principal_attestation=self.principal,
            _connection_override=self.connection,
        )
        self.connection.close.assert_called_once_with()
        self.journal_mode.assert_not_called()
        self._assert_no_runtime_write()
        self.assertEqual(result["schema_version"], RESULT_SCHEMA)
        self.assertEqual(result["operation"], "validate")
        self.assertIsNone(result["initialization"])
        self.assertIsNone(result["runtime_target"])

    def test_validation_rejects_changed_prepared_image_and_closes_snapshot(self) -> None:
        for field in ("logical_digest", "project_commit"):
            with self.subTest(field=field):
                self.digest.return_value = "0" * 64 if field == "logical_digest" else "f" * 64
                self.store._metadata.return_value = {"current_project_commit": 99 if field == "project_commit" else 12}
                self.connection.reset_mock()
                self.digest.reset_mock()
                self.store.validate_scientific_context_initialization.reset_mock()
                with self.assertRaisesRegex(ValueError, "differs from its prepared image"):
                    self._invoke()
                self.connection.close.assert_called_once_with()
                if field == "project_commit":
                    self.store.validate_scientific_context_initialization.assert_not_called()
                    self.digest.assert_not_called()
                else:
                    self.store.validate_scientific_context_initialization.assert_called_once()
                    self.digest.assert_called_once_with(self.connection)
                self._assert_no_runtime_write()

    def test_validation_propagates_core_rejection_without_wal_or_leaked_snapshot(self) -> None:
        for reason in ("source qualification rejected", "same quiesced principal required"):
            with self.subTest(reason=reason):
                self.connection.reset_mock()
                self.store.validate_scientific_context_initialization.side_effect = ValueError(reason)
                self.digest.side_effect = AssertionError("rejected preflight scanned the whole logical image")
                with self.assertRaisesRegex(ValueError, reason):
                    self._invoke()
                self.digest.assert_not_called()
                self.connection.close.assert_called_once_with()
                self._assert_no_runtime_write()

    def test_closed_request_rejects_missing_extra_and_unknown_operation_before_core(self) -> None:
        cases = []
        extra = copy.deepcopy(self.request)
        extra["arbitrary_program"] = "not-admitted"
        cases.append(extra)
        missing = copy.deepcopy(self.request)
        del missing["expected_store_cut"]
        cases.append(missing)
        for field, value in (("schema_version", "not-current"), ("operation", "start")):
            altered = copy.deepcopy(self.request)
            altered[field] = value
            cases.append(altered)
        for request in cases:
            with self.subTest(request=request), self.assertRaises(ValueError):
                self._invoke(request)
        self.store_type.assert_not_called()
        self._assert_no_runtime_write()

    def test_owner_selectors_and_fixed_dot6_scope_cannot_be_redirected(self) -> None:
        other_root = self.root / "other"
        other_root.mkdir()
        for key, value in (
            ("project_id", "project.other"), ("mission_id", "mission.other"),
            ("workspace_root", str(other_root)), ("target_release_sha", "9" * 40),
        ):
            request = copy.deepcopy(self.request)
            request[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "selected owner"):
                self._invoke(request)
        for key, value in (("project_id", "project.other"), ("mission_id", "mission.other")):
            original = self.options[key]
            self.options[key] = value
            request = copy.deepcopy(self.request)
            request[key] = value
            with self.subTest(matching_but_out_of_scope=key), self.assertRaisesRegex(ValueError, "selected owner"):
                self._invoke(request)
            self.options[key] = original
        self.store_type.assert_not_called()
        self._assert_no_runtime_write()

    def test_runtime_request_and_every_store_cut_component_are_exactly_bound(self) -> None:
        request = copy.deepcopy(self.request)
        request["runtime_request"] = None
        with self.assertRaisesRegex(ValueError, "runtime preimage"):
            self._invoke(request)
        for key in ("mission_id", "workspace_root", "target_release_sha"):
            request = copy.deepcopy(self.request)
            request["runtime_request"][key] = "other"
            with self.subTest(runtime_key=key), self.assertRaisesRegex(ValueError, "runtime preimage"):
                self._invoke(request)
        for key in self.cut:
            request = copy.deepcopy(self.request)
            request["expected_store_cut"][key] = 99 if key == "project_commit" else "0" * 64
            with self.subTest(cut_key=key), self.assertRaisesRegex(ValueError, "Store cut differs"):
                self._invoke(request)
        self.store_type.assert_not_called()
        self._assert_no_runtime_write()

    def test_delete_commit_opens_original_runtime_preimage_before_initialization(self) -> None:
        self.request["operation"] = "commit"
        order = Mock()
        order.attach_mock(self.runtime_open, "runtime_open")
        order.attach_mock(self.interface_open, "interface_open")
        order.attach_mock(self.interface.initialize_scientific_context_from_owner, "initialize")
        self._invoke()
        self.assertEqual(order.mock_calls, [
            call.runtime_open(
                self.arguments, {key: None for key in self.options},
                _request_override=self.runtime_request,
            ),
            call.interface_open(
                self.root, expected_project_id=TOOL.DOT6_PROJECT_ID,
                expected_mission_id=TOOL.DOT6_MISSION_ID,
            ),
            call.initialize(**self._scientific_kwargs()),
        ])
        self.immutable.assert_not_called()
        self.store.validate_scientific_context_initialization.assert_not_called()

    def test_failed_initial_runtime_open_never_invokes_the_initialization_writer(self) -> None:
        self.request["operation"] = "commit"
        self.runtime_open.side_effect = ValueError("prepared runtime image changed")
        with self.assertRaisesRegex(ValueError, "prepared runtime image changed"):
            self._invoke()
        self.interface_open.assert_not_called()
        self.interface.initialize_scientific_context_from_owner.assert_not_called()
        self.runtime_facts.assert_not_called()

    def test_wal_replay_skips_original_prewrite_runtime_guard_and_reuses_core_identity(self) -> None:
        self.request["operation"] = "commit"
        self.journal_mode.return_value = "wal"
        self.runtime_open.side_effect = AssertionError("stale pre-initialization cut must not be reopened")
        result = self._invoke()
        self.runtime_open.assert_not_called()
        self.interface.initialize_scientific_context_from_owner.assert_called_once_with(**self._scientific_kwargs())
        self.assertEqual(result["initialization"], self.initialization)
        self.assertEqual(result["runtime_target"], {
            "target_logical_sha256": "4" * 64,
            "target_project_commit": 13,
            "target_root_digest": "2" * 64,
            "target_transition_head": "3" * 64,
            "canonical_authority_digest": "d" * 64,
        })

    def test_commit_rejects_nonquiescent_writer_or_changed_postinitialization_cut(self) -> None:
        self.request["operation"] = "commit"
        self.journal_mode.return_value = "wal"
        for key, value in (
            ("lifecycle", "active"), ("current_writer_epoch", "writer.other"),
            ("current_project_commit", 14), ("current_root_digest", "5" * 64),
            ("transition_head_digest", "6" * 64), ("canonical_authority_digest", "7" * 64),
        ):
            metadata = {**self.post_metadata, key: value}
            self.runtime_facts.return_value = (metadata, "4" * 64)
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "stopped post-initialization cut"):
                self._invoke()

    def test_wrapper_digest_binds_scientific_input_not_validate_commit_envelope(self) -> None:
        scientific = {key: self.request[key] for key in (
            "schema_version", "expected_mission_revision", "expected_mission_payload_sha256",
            "expected_canonical_authority_digest", "expected_store_cut", "context_document",
        )}
        expected = hashlib.sha256(json.dumps(
            scientific, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")).hexdigest()
        validated = self._invoke()
        self.request["operation"] = "commit"
        committed = self._invoke()
        self.assertEqual(validated["request_sha256"], expected)
        self.assertEqual(committed["request_sha256"], expected)

    def test_parser_usage_and_main_route_only_the_closed_owner_verb(self) -> None:
        parsed = TOOL._parser().parse_args([VERB, "--request", str(self.request_path)])
        self.assertEqual(parsed.verb, VERB)
        self.assertEqual(parsed.request, str(self.request_path))
        for argv in ([VERB], [VERB, "--request", "x", "--command", "arbitrary"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                TOOL._parser().parse_args(argv)
        advertised = [item for item in TOOL._usage_contract()["verbs"] if item["name"] == VERB]
        self.assertEqual(len(advertised), 1)
        self.assertIn("no provider or service start", advertised[0]["side_effects"])
        self.request_path.write_text(json.dumps(self.request), encoding="utf-8")
        output = io.StringIO()
        with redirect_stdout(output):
            code = TOOL.main([
                VERB, "--request", str(self.request_path),
                "--workspace-root", str(self.root), "--project-id", TOOL.DOT6_PROJECT_ID,
                "--mission-id", TOOL.DOT6_MISSION_ID, "--format", "json",
            ])
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["verb"], VERB)
        self.assertEqual(payload["data"]["schema_version"], RESULT_SCHEMA)
        self.assertEqual(payload["data"]["operation"], "validate")
        self._assert_no_runtime_write()


if __name__ == "__main__":
    unittest.main()
