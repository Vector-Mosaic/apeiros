"""Stopped model-switch facade; Core transactions and native continuation have separate tests."""
from __future__ import annotations

import copy
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

REPO_ROOT = Path(__file__).resolve().parents[5]
SPEC = importlib.util.spec_from_file_location("rh_mission_model_transition_tool", REPO_ROOT / "scripts/tools/rh_mission.py")
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)
from systems.workstation_control.ops.rh_mission_selection import SelectionError

RELEASE = "a" * 40
PROFILE_DIGEST = "f" * 64
VERB = "owner-transition-model-policy"
OWNER_SCHEMA = "mathematical_research.mission_model_policy_transition_owner_request.v1"
TRANSITION_SCHEMA = "mathematical_research.mission_model_policy_transition.v1"


def profile_read(root: Path) -> dict:
    host = root / "systems/workstation_control/services/rh-mission-host"
    catalog_relative = "systems/workstation_control/services/rh-mission-host/assets/codex-model-catalog.0.153.4.json"
    return {
        "schema_version": "workstation_control.rh_model_runtime_profile_read.v1",
        "release_root": str(root), "release_sha": RELEASE,
        "profile_path": str(host / "assets/model-runtime-profile.v2.json"), "profile_sha256": PROFILE_DIGEST,
        "profile": {"schema_version": "workstation_control.rh_model_runtime_profile.v2", "provider": "openai",
            "model": "fixture-next-model", "reasoning_effort": "ultra", "helper_reasoning_effort": "ultra",
            "native_cli_version": "0.153.4",
            "catalog_relative_path": catalog_relative, "catalog_sha256": "e" * 64},
        "catalog": {"path": str(root / catalog_relative), "sha256": "e" * 64},
        "native_runtime": {"cli_path": str(host / "runtime/codex"), "version": "0.153.4",
            "receipt_path": str(host / "runtime/runtime-identity.json"), "receipt_sha256": "d" * 64},
        "scope": "immutable_release_inputs_and_runtime_receipt_not_model_acceptance",
    }


class ModelPolicyTransitionCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.database = self.root / "workspace.sqlite3"
        self.database.touch()
        self.request_path = self.root / "request.json"
        self.options = {"workspace_root": str(self.root), "project_id": TOOL.DOT6_PROJECT_ID,
                        "mission_id": TOOL.DOT6_MISSION_ID, "format": "json"}
        self.cut = {"project_commit": 97, "current_root_digest": "b" * 64,
                    "transition_head_digest": "c" * 64, "canonical_authority_digest": "d" * 64}
        physical = lambda path: {"device": path.stat().st_dev, "inode": path.stat().st_ino}
        self.transition = {
            "schema": TRANSITION_SCHEMA, "project_id": TOOL.DOT6_PROJECT_ID, "mission_id": TOOL.DOT6_MISSION_ID,
            "workspace_root": str(self.root), "target_release_sha": RELEASE,
            "workspace_identity": physical(self.root), "database_identity": physical(self.database),
            "expected_mission_revision": 8, "expected_mission_payload_sha256": "1" * 64,
            "expected_canonical_authority_digest": "d" * 64, "expected_store_cut": self.cut,
            "target_selection": {"model": "fixture-next-model", "reasoning_effort": "ultra"},
            "target_profile_sha256": PROFILE_DIGEST,
        }
        self.request = {"schema_version": OWNER_SCHEMA, "mode": "validate", "target_release_sha": RELEASE,
            "runtime_lease": {"path": "/run/fixture-runtime.lock", "identity": [1, 2], "sha256": "2" * 64,
                "pid": 1234, "start_ticks": 5678, "uid": 997}, "transition_request": self.transition}
        self.source_policy = {"provider": "openai", "model": "fixture-original-model", "reasoning_effort": "ultra"}
        self.source = SimpleNamespace(payload={"execution_policy": self.source_policy}, payload_digest="1" * 64)
        self.store = SimpleNamespace(paths=object(), get_revision=Mock(return_value=self.source))
        self.lease = SimpleNamespace(uid=997, assert_held=Mock(name="assert_held"))
        self.interface = Mock()
        self.interface.validate_model_policy_transition_from_owner.return_value = {"status": "eligible", "writes": False}
        self.interface.transition_model_policy_from_owner.return_value = {"replayed": False, "command_id": "original-command"}
        self.verification = {"schema_version": "mathematical_research.mission_model_policy_transition_verification.v1",
            "status": "verified", "current_target_verified": True, "writes": False, "command_id": "original-command"}
        self.interface.verify_model_policy_transition_from_owner.return_value = self.verification
        self.profile = profile_read(REPO_ROOT)
        self.profile_reader = self._patch("_read_owner_model_profile", return_value=self.profile)
        self.stopped = self._patch("_stopped_owner_store", return_value=(self.store, self.lease))
        self.opened = self._patch("MissionInterface", return_value=self.interface)
        self.cas = self._patch("EvidenceCAS", return_value=object())
        self._patch("_read_owner_release_commit", return_value=RELEASE)
        uid_patch = patch.object(TOOL.os, "geteuid", return_value=997)
        uid_patch.start()
        self.addCleanup(uid_patch.stop)

    def _patch(self, name: str, **kwargs) -> Mock:
        patcher = patch.object(TOOL, name, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def invoke(self, request: dict | None = None, *, stdin: bytes | None = None) -> dict:
        request = self.request if request is None else request
        if stdin is not None:
            with patch.object(TOOL.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(stdin))):
                return dict(TOOL._run_owner_model_transition(SimpleNamespace(request="-"), self.options))
        self.request_path.write_text(json.dumps(request), encoding="utf-8")
        return dict(TOOL._run_owner_model_transition(SimpleNamespace(request=str(self.request_path)), self.options))

    def inputs(self) -> dict:
        return {key: self.transition[key] for key in ("expected_mission_revision", "expected_mission_payload_sha256",
            "expected_canonical_authority_digest", "expected_store_cut", "target_selection")}

    def test_validate_uses_existing_stopped_owner_and_only_core_validation(self) -> None:
        result = self.invoke()
        self.stopped.assert_called_once_with(self.options, self.request, label="model policy transition")
        self.cas.assert_called_once_with(self.store.paths)
        self.opened.assert_called_once_with(store=self.store, cas=self.cas.return_value, expected_mission_id=TOOL.DOT6_MISSION_ID)
        self.interface.validate_model_policy_transition_from_owner.assert_called_once_with(**self.inputs())
        self.interface.transition_model_policy_from_owner.assert_not_called()
        self.interface.verify_model_policy_transition_from_owner.assert_not_called()
        self.lease.assert_held.assert_called_once_with()
        self.assertEqual(result, {"status": "eligible", "writes": False, "model_runtime_profile": self.profile})

    def test_apply_rechecks_current_target_even_when_original_transition_is_replayed(self) -> None:
        self.request["mode"] = "apply_or_verify"
        self.interface.transition_model_policy_from_owner.return_value = {"replayed": True, "command_id": "original-command"}
        order = Mock()
        order.attach_mock(self.interface.transition_model_policy_from_owner, "apply")
        order.attach_mock(self.interface.verify_model_policy_transition_from_owner, "verify")
        result = self.invoke()
        self.assertEqual(order.mock_calls, [call.apply(**self.inputs()), call.verify(**self.inputs())])
        self.interface.validate_model_policy_transition_from_owner.assert_not_called()
        self.assertEqual(result, {**self.verification, "transition_replayed": True, "model_runtime_profile": self.profile})
        self.assertNotIn("transition_replayed", self.verification)

    def test_verify_never_invokes_validation_or_writer_path(self) -> None:
        self.request["mode"] = "verify"
        result = self.invoke()
        self.interface.verify_model_policy_transition_from_owner.assert_called_once_with(**self.inputs())
        self.interface.validate_model_policy_transition_from_owner.assert_not_called()
        self.interface.transition_model_policy_from_owner.assert_not_called()
        self.assertEqual(result, {**self.verification, "model_runtime_profile": self.profile})

    def test_stale_successful_replay_and_lost_reply_are_not_automatic_retries(self) -> None:
        self.request["mode"] = "apply_or_verify"
        self.interface.transition_model_policy_from_owner.return_value = {"replayed": True}
        self.interface.verify_model_policy_transition_from_owner.side_effect = ValueError("current target changed")
        with self.assertRaisesRegex(ValueError, "current target changed"):
            self.invoke()
        self.interface.transition_model_policy_from_owner.assert_called_once_with(**self.inputs())
        self.interface.verify_model_policy_transition_from_owner.assert_called_once_with(**self.inputs())
        self.interface.reset_mock()
        self.interface.transition_model_policy_from_owner.side_effect = RuntimeError("original reply lost")
        with self.assertRaisesRegex(RuntimeError, "original reply lost"):
            self.invoke()
        self.interface.transition_model_policy_from_owner.assert_called_once_with(**self.inputs())
        self.interface.verify_model_policy_transition_from_owner.assert_not_called()

    def test_closed_requests_wrong_selectors_and_physical_identity_fail_before_core(self) -> None:
        invalid = []
        for key, value in (("extra", True), ("schema_version", "old"), ("mode", "apply"), ("target_release_sha", "0" * 40)):
            request = copy.deepcopy(self.request)
            request[key] = value
            invalid.append(request)
        for key, value in (("extra", True), ("schema", "old"), ("project_id", "project.other"),
                ("mission_id", "mission.other"), ("workspace_root", str(self.root / "other")),
                ("expected_mission_revision", True), ("expected_mission_revision", 0),
                ("expected_mission_payload_sha256", "not-a-digest"), ("expected_canonical_authority_digest", "D" * 64)):
            request = copy.deepcopy(self.request)
            request["transition_request"][key] = value
            invalid.append(request)
        for key in ("workspace_identity", "database_identity"):
            request = copy.deepcopy(self.request)
            request["transition_request"][key]["inode"] += 1
            invalid.append(request)
            request = copy.deepcopy(self.request)
            request["transition_request"][key]["device"] = True
            invalid.append(request)
        request = copy.deepcopy(self.request)
        request["transition_request"]["target_selection"]["provider"] = "openai"
        invalid.append(request)
        for index, request in enumerate(invalid):
            with self.subTest(case=index), self.assertRaises((ValueError, TOOL.MissionInterfaceError)):
                self.invoke(request)
        self.stopped.assert_not_called()
        self.opened.assert_not_called()

    def test_target_and_profile_digest_must_match_the_installed_host_read(self) -> None:
        for key, value in (("model", "other-model"), ("reasoning_effort", "high")):
            request = copy.deepcopy(self.request)
            request["transition_request"]["target_selection"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "exact installed release profile"):
                self.invoke(request)
        request = copy.deepcopy(self.request)
        request["transition_request"]["target_profile_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "exact installed release profile"):
            self.invoke(request)
        self.profile["profile"]["provider"] = "other-provider"
        with self.assertRaisesRegex(ValueError, "exact installed release profile"):
            self.invoke()
        self.stopped.assert_not_called()
        self.opened.assert_not_called()

    def test_explicit_helper_policy_is_bound_and_forwarded_without_inheritance(self) -> None:
        self.profile["profile"]["helper_reasoning_effort"] = "max"
        self.transition["target_selection"]["helper_reasoning_effort"] = "max"
        self.request["mode"] = "apply_or_verify"
        self.verification["schema_version"] = "mathematical_research.mission_model_policy_transition_verification.v2"
        result = self.invoke()
        self.interface.transition_model_policy_from_owner.assert_called_once_with(**self.inputs())
        self.interface.verify_model_policy_transition_from_owner.assert_called_once_with(**self.inputs())
        self.assertEqual(result["model_runtime_profile"]["profile"]["helper_reasoning_effort"], "max")
        self.store.get_revision.assert_called_once_with(TOOL.RevisionRef(
            TOOL.TypedWorkspaceId(TOOL.IdentityKind.MISSION, TOOL.DOT6_MISSION_ID), 8))

    def test_explicit_wrong_helper_policy_is_rejected_before_opening_store(self) -> None:
        self.transition["target_selection"]["helper_reasoning_effort"] = "max"
        with self.assertRaisesRegex(ValueError, "exact installed release profile"):
            self.invoke()
        self.stopped.assert_not_called()
        self.opened.assert_not_called()

    def test_legacy_model_only_request_preserves_actual_v3_source_helper(self) -> None:
        self.source_policy.update(schema_version=3, helper_reasoning_effort="max")
        self.profile["profile"]["helper_reasoning_effort"] = "max"
        self.invoke()
        self.store.get_revision.assert_called_once_with(TOOL.RevisionRef(
            TOOL.TypedWorkspaceId(TOOL.IdentityKind.MISSION, TOOL.DOT6_MISSION_ID), 8))
        self.interface.validate_model_policy_transition_from_owner.assert_called_once_with(**self.inputs())
        self.assertNotIn("helper_reasoning_effort", self.inputs()["target_selection"])

    def test_legacy_model_only_cannot_silently_change_helper_or_use_wrong_preimage(self) -> None:
        self.source_policy.update(schema_version=3, helper_reasoning_effort="max")
        with self.assertRaisesRegex(ValueError, "release profile helper effort"):
            self.invoke()
        self.opened.assert_not_called()
        self.profile["profile"]["helper_reasoning_effort"] = "max"
        self.source.payload_digest = "0" * 64
        with self.assertRaisesRegex(ValueError, "preimage is absent or changed"):
            self.invoke()
        self.opened.assert_not_called()

    def test_wrong_principal_and_changed_lease_do_not_report_success(self) -> None:
        self.lease.uid = 998
        with self.assertRaisesRegex(ValueError, "actual Host lease principal"):
            self.invoke()
        self.opened.assert_not_called()
        self.cas.assert_not_called()
        self.lease.uid = 997
        self.lease.assert_held.side_effect = SelectionError("lease changed")
        with self.assertRaisesRegex(ValueError, "lost its Host lease; preserve the fence and reconcile the exact original operation"):
            self.invoke()
        self.interface.validate_model_policy_transition_from_owner.assert_called_once_with(**self.inputs())
        self.interface.transition_model_policy_from_owner.assert_not_called()

    def test_exact_stdin_request_reaches_the_same_owner_without_a_plan_file(self) -> None:
        arguments = TOOL._parser().parse_args([VERB, "--request", "-"])
        self.assertEqual((arguments.verb, arguments.request), (VERB, "-"))
        raw = (json.dumps(self.request, ensure_ascii=False) + "\n").encode("utf-8")
        with patch.object(TOOL, "_read_request", side_effect=AssertionError("stdin must not open a request file")):
            result = self.invoke(stdin=raw)
        self.assertEqual(result["model_runtime_profile"], self.profile)
        self.stopped.assert_called_once_with(self.options, self.request, label="model policy transition")

    def test_usage_exposes_owner_command_without_granting_research_or_host_bridge_operation(self) -> None:
        usage = TOOL._usage_contract()
        entries = [item for item in usage["verbs"] if item["name"] == VERB]
        self.assertEqual(len(entries), 1)
        self.assertIn("--request FILE|-", entries[0]["request"])
        self.assertIn("same-provider", entries[0]["side_effects"])
        self.assertIn("same-effort model-only", entries[0]["side_effects"])
        self.assertIn("organic-helper effort", entries[0]["side_effects"])
        self.assertIn("paired-selection start fence", entries[0]["side_effects"])
        self.assertNotIn(VERB, TOOL._HOST_BRIDGE_ACTIONS)
        self.assertFalse(any(item["owner_method"] in {
            "transition_model_policy_from_owner", "validate_model_policy_transition_from_owner",
            "verify_model_policy_transition_from_owner"} for item in TOOL._HOST_BRIDGE_ACTIONS.values()))
        self.assertNotIn(VERB, {item["verb"] for item in TOOL._CLI_PROJECTION["verbs"]})
        self.assertNotIn("transition_model_policy", TOOL._CLI_PROJECTION["allowed_operations"])
        self.assertNotIn("transition_model_policy", usage["model_projection"]["allowed_operations"])
        self.stopped.assert_not_called()
        self.opened.assert_not_called()

    def test_stdin_rejects_oversize_duplicate_trailing_and_nonobject_json_before_owner(self) -> None:
        valid = json.dumps(self.request).encode("utf-8")
        for raw in (b" " * ((1 << 20) + 1), valid + b"{}", b'{"mode":"validate","mode":"verify"}', b"[]", b"\xff"):
            with self.subTest(prefix=raw[:24]), self.assertRaises((ValueError, TypeError, UnicodeError)):
                self.invoke(stdin=raw)
        self.profile_reader.assert_not_called()
        self.stopped.assert_not_called()
        self.opened.assert_not_called()


class FormalModelBindingCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = profile_read(REPO_ROOT)
        self.runtime = {
            "release_root": str(REPO_ROOT), "release_commit": RELEASE,
            "state_root": "/fixture/formal-state",
            "codex_executable": self.profile["native_runtime"]["cli_path"],
            "codex_home": "/fixture/codex-home", "outer_containment_id": "fixture-containment",
            "trusted_mcp_server_ids": [], "trusted_app_ids": [], "polling_cadence_seconds": 0.25,
        }

    def test_formal_model_binding_is_derived_exactly_from_the_trusted_installed_profile(self) -> None:
        original_runtime = copy.deepcopy(self.runtime)
        original_profile = copy.deepcopy(self.profile)
        binding = object()
        with patch.object(TOOL, "_read_owner_model_profile", return_value=self.profile) as read, \
             patch.object(TOOL, "CodexReleaseModelBinding", return_value=binding) as construct:
            self.assertIs(TOOL._formal_model_binding(self.runtime), binding)
        read.assert_called_once_with()
        construct.assert_called_once_with(
            release_root=self.profile["release_root"], release_commit=self.profile["release_sha"],
            profile_path=self.profile["profile_path"], profile_sha256=self.profile["profile_sha256"],
            model=self.profile["profile"]["model"], reasoning_effort=self.profile["profile"]["reasoning_effort"],
            catalog_path=self.profile["catalog"]["path"], catalog_sha256=self.profile["catalog"]["sha256"],
            helper_reasoning_effort=self.profile["profile"]["helper_reasoning_effort"],
        )
        self.assertEqual(self.runtime, original_runtime)
        self.assertEqual(self.profile, original_profile)

    def test_formal_model_binding_rejects_another_runtime_root_commit_or_executable(self) -> None:
        with patch.object(TOOL, "_read_owner_model_profile", return_value=self.profile) as read, \
             patch.object(TOOL, "CodexReleaseModelBinding") as construct:
            for key, value in (("release_root", str(REPO_ROOT / "other")),
                               ("release_commit", "0" * 40), ("codex_executable", "/usr/bin/codex")):
                runtime = {**self.runtime, key: value}
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "differs from the executing release model profile"):
                    TOOL._formal_model_binding(runtime)
            self.assertEqual(read.call_count, 3)
            construct.assert_not_called()

    def test_formal_payload_does_not_accept_caller_supplied_model_or_profile_binding(self) -> None:
        payload = {"request": {"selected_bet_sha256": "c" * 64, "correction_basis": None},
                   "binding": {"participantId": "fixture-participant"}, "runtime": self.runtime}
        with patch.object(TOOL, "_read_owner_model_profile") as read, \
             patch.object(TOOL, "CodexReleaseModelBinding") as construct:
            self.assertEqual(TOOL._validate_formal_attempt_payload(payload), payload)
            for section, key, value in (
                ("runtime", "model_binding", {"model": "caller-selected"}),
                ("runtime", "model", "caller-selected"),
                ("runtime", "model_profile_sha256", "0" * 64),
                ("request", "model", "caller-selected"),
                ("request", "reasoning_effort", "low"),
                ("request", "model_binding", {"model": "caller-selected"}),
            ):
                changed = copy.deepcopy(payload)
                changed[section][key] = value
                with self.subTest(section=section, key=key), self.assertRaises(TOOL.MissionInterfaceError):
                    TOOL._validate_formal_attempt_payload(changed)
            read.assert_not_called()
            construct.assert_not_called()


class ModelProfileReaderCliTests(unittest.TestCase):
    def test_profile_reader_preserves_explicit_root_and_helper_settings(self) -> None:
        value = profile_read(REPO_ROOT)
        value["profile"]["reasoning_effort"] = "max"
        value["profile"]["helper_reasoning_effort"] = "ultra"
        completed = SimpleNamespace(returncode=0, stdout=json.dumps(value).encode(), stderr=b"")
        with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE), \
             patch.object(TOOL.subprocess, "run", return_value=completed):
            self.assertEqual(TOOL._read_owner_model_profile(), value)

    def test_profile_reader_keeps_historical_v1_shape_without_inserting_helper_policy(self) -> None:
        value = profile_read(REPO_ROOT)
        value["profile"]["schema_version"] = "workstation_control.rh_model_runtime_profile.v1"
        del value["profile"]["helper_reasoning_effort"]
        value["profile_path"] = str(REPO_ROOT / "systems/workstation_control/services/rh-mission-host/assets/model-runtime-profile.v1.json")
        completed = SimpleNamespace(returncode=0, stdout=json.dumps(value).encode(), stderr=b"")
        with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE), \
             patch.object(TOOL.subprocess, "run", return_value=completed):
            self.assertEqual(TOOL._read_owner_model_profile(), value)

    def test_v2_requires_explicit_supported_helper_and_matching_profile_version_path(self) -> None:
        for defect in ("missing_helper", "unknown_helper", "wrong_profile_path", "unknown_root"):
            value = profile_read(REPO_ROOT)
            if defect == "missing_helper":
                del value["profile"]["helper_reasoning_effort"]
            elif defect == "unknown_helper":
                value["profile"]["helper_reasoning_effort"] = "future-unknown"
            elif defect == "unknown_root":
                value["profile"]["reasoning_effort"] = "future-unknown"
            else:
                value["profile_path"] = str(REPO_ROOT / "systems/workstation_control/services/rh-mission-host/assets/model-runtime-profile.v1.json")
            completed = SimpleNamespace(returncode=0, stdout=json.dumps(value).encode(), stderr=b"")
            with self.subTest(defect=defect), \
                 patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE), \
                 patch.object(TOOL.subprocess, "run", return_value=completed), \
                 self.assertRaises((ValueError, TOOL.MissionInterfaceError)):
                TOOL._read_owner_model_profile()

    def test_profile_reader_invokes_only_its_own_installed_node_wrapper(self) -> None:
        value = profile_read(REPO_ROOT)
        completed = SimpleNamespace(returncode=0, stdout=json.dumps(value).encode(), stderr=b"")
        with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE), \
             patch.object(TOOL.subprocess, "run", return_value=completed) as run:
            self.assertEqual(TOOL._read_owner_model_profile(), value)
        run.assert_called_once_with([
            "/usr/bin/node", str(REPO_ROOT / "systems/workstation_control/services/rh-mission-host/dist/model-runtime-profile.js"),
            "--release-root", str(REPO_ROOT)], capture_output=True, check=False, timeout=30,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})

    def test_wrong_release_failed_wrapper_and_invalid_output_are_rejected(self) -> None:
        invalid = []
        for key, value in (("schema_version", "old"), ("release_root", str(REPO_ROOT / "other")), ("release_sha", "0" * 40)):
            result = profile_read(REPO_ROOT)
            result[key] = value
            invalid.append(SimpleNamespace(returncode=0, stdout=json.dumps(result).encode(), stderr=b""))
        invalid.extend([
            SimpleNamespace(returncode=1, stdout=b"", stderr=b"private wrapper details must not be relayed"),
            SimpleNamespace(returncode=0, stdout=b" " * ((1 << 20) + 1), stderr=b""),
            SimpleNamespace(returncode=0, stdout=b"[]", stderr=b""),
            SimpleNamespace(returncode=0, stdout=b'{"schema_version":"a","schema_version":"b"}', stderr=b""),
        ])
        with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE):
            for completed in invalid:
                with self.subTest(returncode=completed.returncode), \
                     patch.object(TOOL.subprocess, "run", return_value=completed), \
                     self.assertRaises((ValueError, TypeError)) as caught:
                    TOOL._read_owner_model_profile()
                self.assertNotIn("private wrapper details", str(caught.exception))

    def test_incomplete_or_inconsistent_profile_readback_is_not_accepted(self) -> None:
        invalid = []
        for key in ("profile", "profile_sha256", "native_runtime"):
            value = profile_read(REPO_ROOT)
            del value[key]
            invalid.append(value)
        for section, key, changed in (
            ("profile", "model", " padded-model "), ("profile", "schema_version", "old"),
            ("catalog", "path", "/other/catalog.json"), ("catalog", "sha256", "0" * 64),
            ("native_runtime", "version", "0.999.0"), ("native_runtime", "receipt_path", "/other/receipt.json"),
            ("native_runtime", "receipt_sha256", "not-a-digest"),
        ):
            value = profile_read(REPO_ROOT)
            value[section][key] = changed
            invalid.append(value)
        with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE):
            for value in invalid:
                completed = SimpleNamespace(returncode=0, stdout=json.dumps(value).encode(), stderr=b"")
                with self.subTest(value=value), patch.object(TOOL.subprocess, "run", return_value=completed), \
                     self.assertRaises((ValueError, TOOL.MissionInterfaceError)):
                    TOOL._read_owner_model_profile()

    def test_profile_wrapper_timeout_is_a_bounded_read_error_without_retry(self) -> None:
        failure = TOOL.subprocess.TimeoutExpired(cmd=["private-command"], timeout=30)
        with patch.object(TOOL.subprocess, "run", side_effect=failure) as run, \
             self.assertRaisesRegex(ValueError, "read timed out without a Store or provider effect"):
            TOOL._read_owner_model_profile()
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
