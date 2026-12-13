from __future__ import annotations

import copy
import importlib.util
import json
import sys
import tempfile
import unittest
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch


REPO_ROOT = Path(__file__).resolve().parents[5]
SPEC = importlib.util.spec_from_file_location(
    "rh_mission_participant_bridge_tool", REPO_ROOT / "scripts" / "tools" / "rh_mission.py"
)
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)

PARTICIPANT = {
    "participant_id": "participant.executive-a",
    "execution_id": "execution.a.1",
    "native_thread_id": "thread.a.1",
}
QUERY_CONTEXT = {"cursor_mac_key": "ab" * 32}
MATERIAL_REQUEST = {
    "mode": "calculation_materials",
    "materials": [
        {"reference": "capture-artifact:retained-capture#0", "identity": "sha256:" + "b" * 64},
        {"reference": "capture-artifact:retained-capture#1", "identity": "sha256:" + "c" * 64, "include_text": True},
    ],
}
ORGANIZATION_REQUEST = {
    "operation_id": "operation.original",
    "operation": "revise_assignment",
    # These tests check transport. The organization owner validates the domain
    # operation and its actual input, authority, revisions and atomic effect.
    "input": {"assignment_id": "assignment.a", "expected_revision": 1},
}
RECOVERY_CUT = {
    "project_commit": 17,
    "root_digest": "1" * 64,
    "canonical_authority_digest": "2" * 64,
    "source_root_identity": "3" * 64,
}
RECOVERY_REQUEST = {
    "operation_id": "recovery.original",
    "mission_id": "mission.rh",
    "expected_release_sha": "a" * 40,
    "expected_workspace_root_identity": RECOVERY_CUT["source_root_identity"],
    "protected_cut": RECOVERY_CUT,
    "protected_position": None,
}
FORMAL_REQUEST = {"selected_bet_sha256": "b" * 64, "correction_basis": None}
FORMAL_RUNTIME = {
    "release_root": "/fixture/release", "release_commit": "a" * 40,
    "state_root": "/fixture/runtime/formal-attempt", "codex_executable": "/fixture/codex",
    "codex_home": "/fixture/codex-home", "outer_containment_id": "rh-host-boundary.1",
    "trusted_mcp_server_ids": [], "trusted_app_ids": [], "polling_cadence_seconds": 2,
}
STOPPED_OPTIONS = {
    "workspace_root": "/fixture/selected-workspace", "project_id": "project.rh", "mission_id": "mission.rh",
}
STOPPED_RUNTIME_LEASE = {
    "path": "/fixture/host/runtime.lock", "identity": [12, 34], "sha256": "d" * 64,
    "pid": 123, "start_ticks": 456, "uid": 0,
}
# This is an opaque Store request for dispatcher tests. The Store's focused
# transition tests own validation of source state, physical schema and identity.
STOPPED_TRANSITION = {
    "schema": "research-workspace-stopped-schema13.v1", "project_id": "project.rh", "mission_id": "mission.rh",
    "operation_id": "schema13.original", "attempt_id": "schema13.attempt.original",
}


def _stopped_request(*, prepare, mode="apply_or_verify"):
    return {
        "schema_version": ("mathematical_research.stopped_schema13_prepare_owner_request.v1" if prepare
                           else "mathematical_research.stopped_schema13_transition_owner_request.v1"),
        "target_release_sha": "a" * 40, "runtime_lease": copy.deepcopy(STOPPED_RUNTIME_LEASE),
        **({"operation_id": "schema13.original", "attempt_id": "schema13.attempt.original"} if prepare
           else {"mode": mode, "transition_request": copy.deepcopy(STOPPED_TRANSITION)}),
    }


def _envelope(action, payload):
    return {
        "schema_version": TOOL.MISSION_HOST_BRIDGE_REQUEST_SCHEMA_VERSION,
        "action": action,
        "binding": {"project_id": "project.rh", "mission_id": "mission.rh"},
        "payload": payload,
    }


def _parse(action, payload):
    return TOOL._parse_host_bridge_request(
        _envelope(action, payload), project_id="project.rh", mission_id="mission.rh"
    )


def _dispatch(action, payload):
    return TOOL._dispatch_host_bridge_attempt(
        workspace_root="/fixture/selected-workspace",
        project_id="project.rh",
        mission_id="mission.rh",
        action=action,
        payload=payload,
    )


def _semantic_request(operation="orient", payload=None):
    return {
        "schema_version": TOOL.MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
        "operation": operation,
        "input": {} if payload is None else payload,
    }


class ParticipantBridgeCliTests(unittest.TestCase):
    def test_deferred_pack_gate_is_private_and_outlives_only_read_setup(self):
        action = "share_participant_files"
        request = {"operation": "pack_files", "paths": ["sealed.bin"]}
        payload = {"request": request, "binding": PARTICIPANT, "workspace_root": "/fixture/author",
                   "operation_id": "operation.private"}
        for extra in ({"deferPack": True}, {"admit_pack": True}):
            with self.assertRaises(TOOL.MissionInterfaceError):
                _parse(action, {**payload, **extra})
        _, parsed = _parse(action, payload)
        events = []
        gate = Mock(return_value=True)

        def share(received, **kwargs):
            events.append("dispatched")
            self.assertEqual(received, request)
            self.assertEqual(kwargs, {"workspace_root": payload["workspace_root"], "binding": PARTICIPANT,
                                      "operation_id": payload["operation_id"], "admit_pack": gate})
            return {"status": "packed"}

        @contextmanager
        def read_setup(*args):
            events.append("opening")
            yield SimpleNamespace(share_participant_files=share)
            events.append("closed")

        with patch.object(TOOL, "pack_admission_gate", return_value=gate), patch.object(
                TOOL.MissionInterface, "open_read_setup", side_effect=read_setup) as opened, patch.object(
                TOOL.MissionInterface, "open", side_effect=AssertionError("unexpected unscoped open")):
            for other, body in [(action, {**parsed, "request": {"operation": "unpack_files"}}),
                                ("execute_organization_operation", {"request": ORGANIZATION_REQUEST})]:
                with self.assertRaises(TOOL.MissionInterfaceError):
                    _dispatch(other, body)
            opened.assert_not_called()
            self.assertEqual(_dispatch(action, parsed), {"status": "packed"})
            self.assertEqual(events, ["opening", "closed", "dispatched"])
            gate.assert_not_called()

    def test_workspace_failure_metadata_retains_only_closed_owner_types(self):
        for error_type in (TOOL.StaleWriterError, TOOL.WorkspaceIntegrityError, TOOL.WorkspaceStoreError):
            self.assertEqual(TOOL._workspace_error_type_details(error_type("PRIVATE_OWNER_BODY")),
                             {"owner_error_type": error_type.__name__})
        private_subclass = type("PRIVATE_CLASS_NAME", (TOOL.WorkspaceStoreError,), {})
        self.assertEqual(TOOL._workspace_error_type_details(private_subclass("PRIVATE_OWNER_BODY")),
                         {"owner_error_type": "WorkspaceStoreError"})
        self.assertEqual(TOOL._workspace_error_type_details(OSError("PRIVATE_PATH")), {})

    def test_runtime_admission_is_a_closed_private_empty_payload(self):
        self.assertEqual(_parse("admit_participant_runtime", {}), ("admit_participant_runtime", {}))
        for payload in (
            {"binding": PARTICIPANT}, {"host_action": True}, {"request": {}},
            {"writer_owner": "authored-owner"}, {"executive_epoch_id": "old-epoch"},
        ):
            with self.subTest(payload=payload), patch.object(TOOL.MissionInterface, "open") as opened:
                with self.assertRaises(TOOL.MissionInterfaceError):
                    _parse("admit_participant_runtime", payload)
                opened.assert_not_called()

    def test_runtime_admission_dispatches_once_to_the_no_argument_owner_without_epoch_authority(self):
        admitted = {
            "status": "admitted", "mission_id": "mission.rh", "writer_epoch": 2,
            "writer_owner": "mission-runtime:mission.rh", "writer_creation_basis": "same-principal-continuation",
            "project_commit": 7, "current_root_digest": "a" * 64,
            "canonical_authority_digest": "b" * 64,
        }
        failure = TOOL.StaleWriterError("actual current writer owner differs")
        method = Mock(side_effect=[admitted, failure])
        with patch.object(TOOL.MissionInterface, "open", return_value=SimpleNamespace(
            admit_participant_runtime=method,
        )) as opened, patch.object(
            TOOL.MissionInterface, "open_read_setup", side_effect=AssertionError("admission is not read setup")
        ), patch.object(
            TOOL, "_validate_current_epoch_causality", side_effect=AssertionError("no legacy epoch authority")
        ):
            self.assertEqual(_dispatch("admit_participant_runtime", {}), admitted)
            with self.assertRaises(TOOL.StaleWriterError) as raised:
                _dispatch("admit_participant_runtime", {})
        self.assertIs(raised.exception, failure)
        self.assertEqual(opened.call_count, 2)
        self.assertEqual(method.call_args_list, [call(), call()])

    def test_explicit_end_stage_admission_preserves_exact_result_and_owner_refusal(self):
        payload = {"closeout": True, "admitted_result_digest": "c" * 64}
        self.assertEqual(_parse("admit_participant_runtime", payload), ("admit_participant_runtime", payload))
        method = Mock(return_value={"runtime_kind": "terminal_custody"})
        with patch.object(TOOL.MissionInterface, "open", return_value=SimpleNamespace(admit_participant_runtime=method)):
            self.assertEqual(_dispatch("admit_participant_runtime", payload), {"runtime_kind": "terminal_custody"})
        method.assert_called_once_with(**payload)
        for invalid in ({"closeout": True}, {"closeout": "true", "admitted_result_digest": "c" * 64},
                        {"admitted_result_digest": "c" * 64}, {"closeout": False, "admitted_result_digest": "c" * 64},
                        {"closeout": True, "admitted_result_digest": "other"}):
            with self.subTest(invalid=invalid), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("admit_participant_runtime", invalid)

    def test_every_participant_route_rejects_authored_or_old_epoch_authority(self):
        payloads = {
            "read_organization": {"request": {"mode": "list", "kind": "investigation"}},
            "execute_organization_operation": {
                "request": ORGANIZATION_REQUEST, "host_action": False,
            },
            "participant_orientation": {},
            "original_participant_operation": {"operation_id": "operation.original"},
            "execute_participant_semantic_operation": {"request": _semantic_request()},
            "execute_participant_research_read": {
                "request": {"mode": "usage"},
                "participant_query_context": QUERY_CONTEXT,
            },
            "capture_participant_material_observation": {"observation": {"source": "native"}},
            "share_participant_files": {"request": {"operation": "pack_files", "paths": ["table"]},
                                       "workspace_root": "/fixture/participant", "operation_id": "files.original"},
            "issue_participant_formal_grant": {"request": {"case_id": "case.exact"}},
            "execute_participant_formal": {"request": {"case_id": "case.exact"}, "grant": {"grant_id": "grant.exact"}},
            "open_participant_admission_case": {"request": {"candidate_id": "candidate.exact"}},
            "execute_participant_formal_attempt": {"request": FORMAL_REQUEST, "runtime": FORMAL_RUNTIME},
        }
        invalid_bindings = [
            {**PARTICIPANT, "role": "role1"},
            {**PARTICIPANT, "authority": {"current_holder": True}},
            {**PARTICIPANT, "executive_epoch_id": "epoch.previous"},
            {"participantId": "participant.a", "executionId": "execution.a", "nativeThreadId": "thread.a"},
            {"rootThreadId": "thread.root", "executiveEpochId": "epoch.previous"},
            *[
                {key: value for key, value in PARTICIPANT.items() if key != missing}
                for missing in PARTICIPANT
            ],
            *[
                {**PARTICIPANT, key: invalid}
                for key in PARTICIPANT for invalid in ("", " ", None, 7)
            ],
        ]
        for action, payload in payloads.items():
            self.assertEqual(_parse(action, {**payload, "binding": PARTICIPANT})[0], action)
            for binding in invalid_bindings:
                with self.subTest(action=action, binding=binding), patch.object(
                    TOOL.MissionInterface, "open"
                ) as opened, patch.object(TOOL.MissionInterface, "open_read_setup") as read_opened:
                    with self.assertRaises(TOOL.MissionInterfaceError):
                        _parse(action, {**payload, "binding": binding})
                    opened.assert_not_called()
                    read_opened.assert_not_called()

    def test_organization_transport_is_closed_and_host_action_cannot_mix_with_participant(self):
        participant_payload = {
            "request": ORGANIZATION_REQUEST, "binding": PARTICIPANT, "host_action": False,
        }
        host_payload = {"request": ORGANIZATION_REQUEST, "host_action": True}
        self.assertEqual(_parse("execute_organization_operation", participant_payload)[1], participant_payload)
        self.assertEqual(_parse("execute_organization_operation", host_payload)[1], host_payload)
        for payload in (
            {**participant_payload, "host_action": True},
            {"request": ORGANIZATION_REQUEST, "host_action": False},
            *[{**participant_payload, "host_action": invalid} for invalid in (None, 0, 1, "true")],
            {**participant_payload, "method": "_writer_lease"},
            {**participant_payload, "authority": "role1"},
            {**participant_payload, "request": {**ORGANIZATION_REQUEST, "role": "role1"}},
            {**participant_payload, "request": {**ORGANIZATION_REQUEST, "operation_id": ""}},
            {**participant_payload, "request": {**ORGANIZATION_REQUEST, "input": []}},
        ):
            with self.subTest(payload=payload), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("execute_organization_operation", payload)
        for request in (
            {"mode": "execute"}, {"mode": "list", "path": "/private/source"},
            {"mode": "read", "role": "role1"}, {"kind": "participant"},
        ):
            with self.subTest(request=request), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("read_organization", {"request": request, "binding": PARTICIPANT})

    def test_scientific_request_cannot_assert_participant_identity_or_global_checkpoint(self):
        from research_core.mission_operation_contract import project_model_usage

        checkpoint = TOOL.deep_thaw(project_model_usage(for_operation="checkpoint"))["examples"][0]["call"]
        checkpoint_request = _semantic_request("checkpoint", checkpoint["input"])
        for request in (
            {**_semantic_request(), "participant_id": PARTICIPANT["participant_id"]},
            {**_semantic_request(), "operation_id": "scientific.original"},
            _semantic_request("orient", {"role": "role1"}),
            checkpoint_request,
        ):
            with self.subTest(request=request), self.assertRaises(
                (TOOL.MissionInterfaceError, TOOL.MissionOperationContractError)
            ):
                _parse("execute_participant_semantic_operation", {
                    "request": request, "binding": PARTICIPANT,
                })

    def test_semantic_shape_rejection_marks_only_an_undispatched_request(self):
        action = "execute_participant_semantic_operation"
        project_id, mission_id = TOOL.BSD_PROJECT_ID, TOOL.BSD_MISSION_ID
        kinds = ("candidate", "evidence", "candidate", "candidate", "evidence", "evidence", "evidence")
        material = [
            {"id": f"{kind}:source-{number}", "revision": 1, "why": f"Source {number} grounds this estimate."}
            for number, kind in enumerate(kinds)
        ]
        context = {"context_id": "context:active-question", "subject": "A research question",
                   "question": "Which estimates apply?", "material": material,
                   "known_omissions": ["The general case is open."],
                   "restricted_uses": ["The estimate applies to this family."]}
        location = "$.input.material[0].revision"
        code = "mission_operation_request_invalid"

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def invoke(request, name):
                envelope = _envelope(action, {"binding": PARTICIPANT, "request": request,
                                              "operation_id": f"operation.{name}"})
                envelope["binding"] = {"project_id": project_id, "mission_id": mission_id}
                source, response = root / f"{name}.request.json", root / f"{name}.response.json"
                source.write_text(json.dumps(envelope), encoding="utf-8")
                self.assertEqual(TOOL.main(["host-bridge", "--workspace-root", str(root / "workspace"),
                                            "--project-id", project_id, "--mission-id", mission_id,
                                            "--request", str(source), "--response", str(response),
                                            "--format", "json"]), 1)
                error, = json.loads(response.read_text(encoding="utf-8"))["errors"]
                return error

            with patch.object(TOOL.MissionInterface, "open") as opened:
                rejected = invoke(_semantic_request("record_context", context), "invalid")
                opened.assert_not_called()
                self.assertEqual((rejected["code"], rejected["location"], rejected["dispatch_state"]),
                                 (code, location, "not_started"))
                refused = invoke(_semantic_request("unknown"), "unknown")
                opened.assert_not_called()
                self.assertEqual(refused["code"], "mission_operation_not_allowed")
                self.assertNotIn("dispatch_state", refused)

                for source in material:
                    del source["revision"]
                method = opened.return_value.execute_participant_semantic_operation
                method.side_effect = TOOL.MissionOperationContractError(code, location, rejected["message"])
                downstream = invoke(_semantic_request("record_context", context), "dispatched")
                method.assert_called_once()
                self.assertEqual(downstream, {k: v for k, v in rejected.items() if k != "dispatch_state"})

    def test_query_signing_context_stays_closed_and_outside_scientific_request(self):
        payload = {
            "request": _semantic_request(), "binding": PARTICIPANT,
            "participant_query_context": QUERY_CONTEXT,
            "operation_id": "scientific.original",
        }
        _, parsed = _parse("execute_participant_semantic_operation", payload)
        self.assertEqual(parsed["request"], _semantic_request())
        self.assertEqual(parsed["participant_query_context"], QUERY_CONTEXT)
        self.assertEqual(parsed["operation_id"], "scientific.original")
        self.assertNotIn("operation_id", parsed["request"])
        with self.assertRaises(TOOL.MissionInterfaceError):
            _parse("execute_participant_semantic_operation", {**payload, "operation_id": ""})
        for context in (
            {}, {**QUERY_CONTEXT, "role": "role1"}, {"cursor_mac_key": "not-a-key"},
            {"cursor_mac_key": "AB" * 32}, None,
        ):
            with self.subTest(context=context), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("execute_participant_semantic_operation", {
                    **payload, "participant_query_context": context,
                })

    def test_mutation_uses_fresh_owner_and_leaves_current_authority_to_atomic_owner(self):
        original = copy.deepcopy(ORGANIZATION_REQUEST)
        committed = {"status": "completed", "operation_id": original["operation_id"], "changes": []}
        owner_method = Mock(return_value=committed)
        facade = SimpleNamespace(execute_organization_operation=owner_method)
        stale_holder = TOOL.MissionInterfaceError(
            "organization_authority_changed", "Current responsibility changed before commitment."
        )
        replacement = Mock(side_effect=stale_holder)
        payload = {"request": original, "binding": PARTICIPANT, "host_action": False}
        _, parsed = _parse("execute_organization_operation", payload)
        with patch.object(TOOL.MissionInterface, "open", side_effect=[
            facade, SimpleNamespace(execute_organization_operation=replacement),
        ]) as opened, patch.object(
            TOOL.MissionInterface, "open_read_setup", side_effect=AssertionError("write used read setup")
        ), patch.object(
            TOOL, "_validate_current_epoch_causality", side_effect=AssertionError("old Epoch authority")
        ):
            self.assertEqual(_dispatch("execute_organization_operation", parsed), committed)
            with self.assertRaises(TOOL.MissionInterfaceError) as raised:
                _dispatch("execute_organization_operation", parsed)
        self.assertIs(raised.exception, stale_holder)
        self.assertEqual(opened.call_count, 2)
        for method in (owner_method, replacement):
            method.assert_called_once_with(original, binding=PARTICIPANT, host_action=False)
        self.assertEqual(ORGANIZATION_REQUEST, original)

    def test_read_setup_is_fresh_and_released_before_each_owner_read(self):
        events = []
        requests = (
            ("read_organization", {"request": {"mode": "list", "kind": "investigation"}, "binding": PARTICIPANT}, ({"mode": "list", "kind": "investigation"},)),
            ("read_organization", {"request": MATERIAL_REQUEST, "binding": PARTICIPANT}, (MATERIAL_REQUEST,)),
            ("participant_orientation", {"binding": PARTICIPANT}, ()),
            ("original_participant_operation", {"operation_id": "operation.original", "binding": PARTICIPANT}, ("operation.original",)),
        )
        for action, payload, positional in requests:
            with self.subTest(action=action):
                events.clear()
                calls = []

                @contextmanager
                def read_setup(*args, **kwargs):
                    generation = len(calls) + 1
                    events.append((generation, "setup_open"))

                    def owner(*actual, **options):
                        self.assertEqual(events[-1], (generation, "setup_closed"))
                        self.assertEqual(actual, positional)
                        self.assertEqual(options, {"binding": PARTICIPANT})
                        calls.append(generation)
                        return {"generation": generation}

                    try:
                        yield SimpleNamespace(**{action: owner})
                    finally:
                        events.append((generation, "setup_closed"))

                with patch.object(TOOL.MissionInterface, "open_read_setup", side_effect=read_setup) as opened, patch.object(
                    TOOL.MissionInterface, "open", side_effect=AssertionError("read used mutable setup")
                ), patch.object(
                    TOOL, "_validate_current_epoch_causality", side_effect=AssertionError("old Epoch authority")
                ):
                    self.assertEqual(_dispatch(action, payload), {"generation": 1})
                    self.assertEqual(_dispatch(action, payload), {"generation": 2})
                self.assertEqual(opened.call_count, 2)
                self.assertEqual(calls, [1, 2])

    def test_participant_semantic_and_research_read_dispatch_do_not_use_epoch_authority(self):
        requests = (
            ("execute_participant_semantic_operation", _semantic_request()),
            ("execute_participant_research_read", {"mode": "usage"}),
        )
        for action, request in requests:
            with self.subTest(action=action):
                denied = TOOL.MissionInterfaceError("participant_execution_changed", "Execution is no longer current.")
                owner = Mock(side_effect=denied)

                @contextmanager
                def read_setup(*_args, **_kwargs):
                    yield SimpleNamespace(**{action: owner})

                with patch.object(TOOL.MissionInterface, "open_read_setup", side_effect=read_setup), patch.object(
                    TOOL.MissionInterface, "open", side_effect=AssertionError("read used mutable setup")
                ), patch.object(
                    TOOL, "_validate_current_epoch_causality", side_effect=AssertionError("old Epoch authority")
                ), self.assertRaises(TOOL.MissionInterfaceError) as raised:
                    _dispatch(action, {
                        "request": request, "binding": PARTICIPANT,
                        "participant_query_context": QUERY_CONTEXT,
                        **({"operation_id": "scientific.original"} if action == "execute_participant_semantic_operation" else {}),
                    })
                self.assertIs(raised.exception, denied)
                owner.assert_called_once_with(
                    request, binding=PARTICIPANT, participant_query_context=QUERY_CONTEXT,
                    **({"operation_id": "scientific.original"} if action == "execute_participant_semantic_operation" else {}),
                )

    def test_capture_preserves_observation_and_actor_without_semantic_authority_promotion(self):
        observation = {"source": "native", "text": "A conditional argument; no established claim."}
        receipt = {"captured": True, "material_id": "material.original"}
        capture = Mock(return_value=receipt)
        _, payload = _parse("capture_participant_material_observation", {
            "observation": observation, "binding": PARTICIPANT,
        })
        with patch.object(TOOL.MissionInterface, "open", return_value=SimpleNamespace(
            capture_participant_material_observation=capture
        )), patch.object(
            TOOL, "_validate_current_epoch_causality", side_effect=AssertionError("old Epoch authority")
        ):
            self.assertEqual(_dispatch("capture_participant_material_observation", payload), receipt)
        capture.assert_called_once_with(observation, binding=PARTICIPANT)

    def test_missing_acknowledgement_is_not_retried_or_rebound_to_successor(self):
        lost_reply = OSError("Response lost after the owner's possible effect.")
        execute = Mock(side_effect=lost_reply)
        original_request = copy.deepcopy(ORGANIZATION_REQUEST)
        with patch.object(TOOL.MissionInterface, "open", return_value=SimpleNamespace(
            execute_organization_operation=execute
        )), patch.object(
            TOOL, "_validate_current_epoch_causality", side_effect=AssertionError("old Epoch authority")
        ), self.assertRaises(OSError) as raised:
            TOOL._run_validated_host_bridge(
                workspace_root="/fixture/selected-workspace", project_id="project.rh",
                mission_id="mission.rh", action="execute_organization_operation",
                payload={"request": original_request, "binding": PARTICIPANT, "host_action": False},
                warnings=None,
            )
        self.assertIs(raised.exception, lost_reply)
        execute.assert_called_once_with(original_request, binding=PARTICIPANT, host_action=False)

        successor = {"participant_id": "participant.executive-b", "execution_id": "execution.b.1", "native_thread_id": "thread.b.1"}
        original_outcome = {"operation_id": original_request["operation_id"], "author": PARTICIPANT, "status": "completed"}
        read = Mock(return_value=original_outcome)

        @contextmanager
        def read_setup(*_args, **_kwargs):
            yield SimpleNamespace(original_participant_operation=read)

        with patch.object(TOOL.MissionInterface, "open_read_setup", side_effect=read_setup), patch.object(
            TOOL, "_validate_current_epoch_causality", side_effect=AssertionError("old Epoch authority")
        ):
            result = _dispatch("original_participant_operation", {
                "operation_id": original_request["operation_id"], "binding": successor,
            })
        self.assertEqual(result, original_outcome)
        read.assert_called_once_with(original_request["operation_id"], binding=successor)
        self.assertEqual(execute.call_count, 1)

    def test_retained_formal_grant_is_private_outer_bridge_context(self):
        action = "issue_participant_formal_grant"
        request = {"participant_id": "participant.reviewer", "assignment_revision": 3}
        retained = {"grant_digest_sha256": "a" * 64, "project_commit_cut": 23}
        payload = {"request": request, "binding": PARTICIPANT, "retained_grant": retained}
        _, parsed = _parse(action, payload)
        self.assertEqual(parsed, payload)
        owner = Mock(return_value=retained)
        with patch.object(TOOL.MissionInterface, "open", return_value=SimpleNamespace(**{action: owner})):
            self.assertEqual(_dispatch(action, parsed), retained)
        owner.assert_called_once_with(request, binding=PARTICIPANT, retained_grant=retained)
        for invalid in (None, 0, [], "grant.other"):
            with self.subTest(invalid=invalid), self.assertRaises(TOOL.MissionInterfaceError):
                _parse(action, {**payload, "retained_grant": invalid})
        with self.assertRaises(TOOL.MissionInterfaceError):
            _parse("open_participant_admission_case", payload)

    def test_formal_route_preserves_exact_grant_and_authenticated_actor_without_inventing_formal_power(self):
        request = {"case_id": "case.exact", "target_revision": 2}
        grant = {"grant_id": "grant.exact", "case_id": "case.exact", "participant_id": PARTICIPANT["participant_id"]}
        denied = TOOL.MissionInterfaceError("formal_grant_ineligible", "Formal eligibility is owned by the exact case owner.")
        for action in (
            "issue_participant_formal_grant", "execute_participant_formal",
            "open_participant_admission_case",
        ):
            with self.subTest(action=action):
                payload = {"request": request, "binding": PARTICIPANT}
                if action == "execute_participant_formal":
                    payload["grant"] = grant
                if action != "issue_participant_formal_grant":
                    payload["operation_id"] = "formal.original"
                _, parsed = _parse(action, payload)
                self.assertNotIn("operation_id", parsed["request"])
                if "grant" in parsed:
                    self.assertNotIn("operation_id", parsed["grant"])
                owner = Mock(side_effect=denied)
                with patch.object(TOOL.MissionInterface, "open", return_value=SimpleNamespace(**{action: owner})), patch.object(
                    TOOL, "_validate_current_epoch_causality", side_effect=AssertionError("old Epoch authority")
                ), self.assertRaises(TOOL.MissionInterfaceError) as raised:
                    _dispatch(action, parsed)
                self.assertIs(raised.exception, denied)
                options = {"binding": PARTICIPANT}
                if action == "execute_participant_formal":
                    options["grant"] = grant
                if action != "issue_participant_formal_grant":
                    options["operation_id"] = "formal.original"
                owner.assert_called_once_with(request, **options)
        for action in ("execute_participant_formal", "open_participant_admission_case"):
            for operation_id in ("", " ", None, False, 7, {}, []):
                with self.subTest(action=action, operation_id=operation_id), self.assertRaises(TOOL.MissionInterfaceError):
                    _parse(action, {
                        "request": request, "binding": PARTICIPANT, "operation_id": operation_id,
                        **({"grant": grant} if action == "execute_participant_formal" else {}),
                    })
        for invalid in (None, [], "grant.exact"):
            with self.subTest(grant=invalid), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("execute_participant_formal", {
                    "request": request, "grant": invalid, "binding": PARTICIPANT,
                })
        with self.assertRaises(TOOL.MissionInterfaceError):
            _parse("execute_participant_formal", {"request": request, "binding": PARTICIPANT})

    def test_recovery_source_request_requires_exact_closed_mission_release_workspace_and_cut(self):
        for protected_cut in (None, RECOVERY_CUT):
            request = {**RECOVERY_REQUEST, "protected_cut": protected_cut}
            self.assertEqual(_parse("prepare_recovery_source", {"request": request}), (
                "prepare_recovery_source", {"request": request},
            ))
        invalid_requests = (
            {**RECOVERY_REQUEST, "operation_id": ""},
            {**RECOVERY_REQUEST, "mission_id": "mission.other"},
            {**RECOVERY_REQUEST, "expected_release_sha": "main"},
            {**RECOVERY_REQUEST, "expected_release_sha": "a" * 39},
            {**RECOVERY_REQUEST, "expected_workspace_root_identity": "/fixture/database.db"},
            {**RECOVERY_REQUEST, "expected_workspace_root_identity": "A" * 64},
            {**RECOVERY_REQUEST, "executive_epoch_id": "epoch.previous"},
            {**RECOVERY_REQUEST, "source_path": "/fixture/another.db"},
            {key: value for key, value in RECOVERY_REQUEST.items() if key != "protected_cut"},
            *[
                {**RECOVERY_REQUEST, "protected_cut": {**RECOVERY_CUT, "project_commit": value}}
                for value in (True, -1, 1 << 53, "17")
            ],
            *[
                {**RECOVERY_REQUEST, "protected_cut": {**RECOVERY_CUT, key: "invalid"}}
                for key in ("root_digest", "canonical_authority_digest", "source_root_identity")
            ],
            {**RECOVERY_REQUEST, "protected_cut": {**RECOVERY_CUT, "executive_epoch_id": "epoch.previous"}},
            {**RECOVERY_REQUEST, "protected_cut": {key: value for key, value in RECOVERY_CUT.items() if key != "root_digest"}},
        )
        for request in invalid_requests:
            with self.subTest(request=request), patch.object(TOOL.MissionInterface, "open") as opened:
                with self.assertRaises(TOOL.MissionInterfaceError):
                    _parse("prepare_recovery_source", {"request": request})
                opened.assert_not_called()
        for extra in (
            {"binding": PARTICIPANT}, {"host_action": True}, {"checkpoint": True},
            {"method": "capture_checkpoint"},
        ):
            with self.subTest(extra=extra), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("prepare_recovery_source", {"request": RECOVERY_REQUEST, **extra})

    def test_formal_attempt_uses_current_participant_authority_and_host_runtime_without_epoch_fallback(self):
        payload = {"request": FORMAL_REQUEST, "binding": PARTICIPANT, "runtime": FORMAL_RUNTIME,
                   "operation_id": "formal-attempt.original"}
        _, parsed = _parse("execute_participant_formal_attempt", payload)
        participant_authority = Mock(return_value=None)
        forbidden = Mock(side_effect=AssertionError("Formal attempt borrowed old Epoch authority"))
        guarded_effect = Mock(side_effect=lambda _operation, _request, **options: options["execute"]())
        facade = SimpleNamespace(_participant_authority=participant_authority, _direct_epoch_authority=forbidden,
                                 _execute_participant_effect=guarded_effect)
        with patch.object(TOOL.MissionInterface, "open", return_value=facade), patch.object(
            TOOL, "_validate_current_epoch_causality", side_effect=forbidden
        ), patch.object(TOOL, "build_formal_attempt_adapter") as adapter, self.assertRaises(
            TOOL.MissionInterfaceError
        ) as raised:
            _dispatch("execute_participant_formal_attempt", parsed)
        self.assertEqual(raised.exception.code, "mission_host_bridge_binding_mismatch")
        participant_authority.assert_called_once_with(PARTICIPANT)
        args, options = guarded_effect.call_args
        self.assertEqual(args, ("participant_formal_attempt", {"request": FORMAL_REQUEST, "runtime": FORMAL_RUNTIME}))
        self.assertEqual(options["binding"], PARTICIPANT)
        self.assertEqual(options["operation_id"], "formal-attempt.original")
        self.assertTrue(callable(options["execute"]))
        forbidden.assert_not_called()
        adapter.assert_not_called()
        for request in (
            {**FORMAL_REQUEST, "runtime": {"codex_home": "/caller/choice"}},
            {**FORMAL_REQUEST, "release_root": "/caller/release"},
            {**FORMAL_REQUEST, "executive_epoch_id": "epoch.previous"},
        ):
            with self.subTest(request=request), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("execute_participant_formal_attempt", {**payload, "request": request})
        for operation_id in ("", " ", None, False, 7, {}, []):
            with self.subTest(operation_id=operation_id), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("execute_participant_formal_attempt", {**payload, "operation_id": operation_id})

    def test_formal_attempt_original_guard_does_not_repeat_authority_or_runtime_work(self):
        payload = {"request": FORMAL_REQUEST, "binding": PARTICIPANT, "runtime": FORMAL_RUNTIME,
                   "operation_id": "formal-attempt.original"}
        _, parsed = _parse("execute_participant_formal_attempt", payload)
        unresolved = TOOL.MissionInterfaceError("mission_operation_unavailable", "Recover the retained Host response or inspect the original participant operation.")
        for outcome in (unresolved,):
            with self.subTest(outcome=outcome):
                # Committed original effects require recovery, not an invented
                # replayed response. The Core guard precedes the callback.
                guard = Mock(side_effect=outcome)
                forbidden = Mock(side_effect=AssertionError("Original operation repeated formal runtime or authority work"))
                facade = SimpleNamespace(_execute_participant_effect=guard, _participant_authority=forbidden,
                                         _direct_epoch_authority=forbidden)
                with patch.object(TOOL.MissionInterface, "open", return_value=facade), patch.object(
                    TOOL, "_validate_current_epoch_causality", side_effect=forbidden
                ), patch.object(TOOL, "build_formal_attempt_adapter", side_effect=forbidden), patch.object(
                    TOOL, "execute_formal_attempt_operation", side_effect=forbidden
                ), patch.object(TOOL, "FormalAttemptRuntimeFacts", side_effect=forbidden
                ):
                    with self.assertRaises(TOOL.MissionInterfaceError) as raised:
                        _dispatch("execute_participant_formal_attempt", parsed)
                    self.assertIs(raised.exception, outcome)
                guard.assert_called_once()
                args, options = guard.call_args
                self.assertEqual(args, ("participant_formal_attempt", {"request": FORMAL_REQUEST, "runtime": FORMAL_RUNTIME}))
                self.assertEqual(options["binding"], PARTICIPANT)
                self.assertEqual(options["operation_id"], "formal-attempt.original")
                self.assertTrue(callable(options["execute"]))
                forbidden.assert_not_called()

    def test_recovery_historical_position_is_exact_optional_content_of_required_field(self):
        position = {key: RECOVERY_CUT[key] for key in ("project_commit", "root_digest", "source_root_identity")}
        for action in ("prepare_recovery_source", "read_recovery_source", "reconcile_recovery_source"):
            for protected_cut in (None, RECOVERY_CUT):
                request = {**RECOVERY_REQUEST, "protected_cut": protected_cut, "protected_position": position}
                with self.subTest(action=action, protected_cut=protected_cut):
                    self.assertEqual(_parse(action, {"request": request}), (action, {"request": request}))
            invalid_requests = (
                {key: value for key, value in RECOVERY_REQUEST.items() if key != "protected_position"},
                *[{**RECOVERY_REQUEST, "protected_position": value} for value in (False, [], "position", RECOVERY_CUT)],
                *[{**RECOVERY_REQUEST, "protected_position": {**position, "project_commit": value}}
                  for value in (True, -1, 1 << 53, "17", 18)],
                *[{**RECOVERY_REQUEST, "protected_position": {**position, "root_digest": value}}
                  for value in ("invalid", "4" * 64)],
                {**RECOVERY_REQUEST, "protected_position": {**position, "source_root_identity": "4" * 64}},
                {**RECOVERY_REQUEST, "protected_position": {**position, "source_path": "/caller/source"}},
            )
            for request in invalid_requests:
                with self.subTest(action=action, request=request), self.assertRaises(TOOL.MissionInterfaceError):
                    _parse(action, {"request": request})

    def test_calculation_material_reads_require_exact_selections_and_authenticated_caller(self):
        payload = {"request": MATERIAL_REQUEST, "binding": PARTICIPANT}
        self.assertEqual(_parse("read_organization", payload), ("read_organization", payload))
        invalid = (
            {"request": MATERIAL_REQUEST},
            {**payload, "host_action": True},
            {**payload, "request": {**MATERIAL_REQUEST, "path": "/caller/source"}},
            {**payload, "request": {**MATERIAL_REQUEST, "mode": "inspect"}},
            *[{**payload, "request": {**MATERIAL_REQUEST, "materials": value}} for value in (None, {}, "all")],
            *[{**payload, "request": {**MATERIAL_REQUEST, "materials": [material]}} for material in (
                None, {}, {"reference": "capture-artifact:retained-capture#0"},
                {"reference": "capture-artifact:retained-capture#0", "identity": ""},
                {"reference": " ", "identity": "sha256:" + "b" * 64},
                {**MATERIAL_REQUEST["materials"][0], "path": "/caller/source"},
                {**MATERIAL_REQUEST["materials"][0], "include_text": "true"},
                {**MATERIAL_REQUEST["materials"][0], "include_text": 1},
            )],
        )
        for candidate in invalid:
            with self.subTest(payload=candidate), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("read_organization", candidate)

    def test_targeted_organization_usage_wire_only_accepts_one_operation_name(self):
        request = {"mode": "usage", "for_operation": "assign_work"}
        for binding in ({}, {"binding": PARTICIPANT}):
            payload = {"request": request, **binding}
            self.assertEqual(_parse("read_organization", payload), ("read_organization", payload))
        for invalid in (
            {**request, "mode": "read"}, {**request, "kind": "participant"},
            {**request, "for_operation": None}, {**request, "for_operation": " "},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("read_organization", {"request": invalid, "binding": PARTICIPANT})

    def test_organization_original_and_execution_reads_preserve_host_and_participant_boundaries(self):
        host_requests = ({"mode": "original_operation", "id": "operation.original"}, {"mode": "mission_execution"},
                         {"mode": "mission_execution", "known_proof_progress": "e" * 64})
        participant_requests = (
            {"mode": "prepare_operation", "request": ORGANIZATION_REQUEST},
            *[{"mode": "authorize_execution_control", "id": "execution.other", "action": action}
              for action in ("poll", "write", "interrupt", "terminate", "readOperation")],
        )
        for request in host_requests:
            with self.subTest(request=request):
                self.assertEqual(_parse("read_organization", {"request": request})[1], {"request": request})
                with self.assertRaises(TOOL.MissionInterfaceError):
                    _parse("read_organization", {"request": request, "binding": PARTICIPANT})
        for request in participant_requests:
            with self.subTest(request=request):
                self.assertEqual(_parse("read_organization", {"request": request, "binding": PARTICIPANT})[1],
                                 {"request": request, "binding": PARTICIPANT})
                with self.assertRaises(TOOL.MissionInterfaceError):
                    _parse("read_organization", {"request": request})
        malformed = (
            ({"mode": "original_operation", "id": ""}, {}),
            ({"mode": "original_operation", "id": "operation.original", "retry": True}, {}),
            ({"mode": "mission_execution", "id": "mission.rh"}, {}),
            ({"mode": "mission_execution", "known_proof_progress": None}, {}),
            ({"mode": "usage", "known_proof_progress": "e" * 64}, {}),
            ({"mode": "prepare_operation", "request": {**ORGANIZATION_REQUEST, "host_action": True}}, {"binding": PARTICIPANT}),
            ({"mode": "prepare_operation", "request": {**ORGANIZATION_REQUEST, "input": []}}, {"binding": PARTICIPANT}),
            ({"mode": "authorize_execution_control", "id": "execution.other", "action": "shell"}, {"binding": PARTICIPANT}),
            ({"mode": "authorize_execution_control", "id": "", "action": "poll"}, {"binding": PARTICIPANT}),
            ({"mode": "authorize_execution_control", "id": "execution.other", "action": "poll", "path": "/caller"}, {"binding": PARTICIPANT}),
            ({"mode": "inspect", "request": ORGANIZATION_REQUEST}, {"binding": PARTICIPANT}),
            ({"mode": "inspect", "action": "poll"}, {"binding": PARTICIPANT}),
        )
        for request, binding in malformed:
            with self.subTest(request=request), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("read_organization", {"request": request, **binding})

    def test_recovery_source_dispatch_is_independent_of_scientific_checkpoint_and_preserves_callbacks(self):
        result = {
            "operation_id": RECOVERY_REQUEST["operation_id"], "status": "published",
            "recovery_cut": RECOVERY_CUT, "source_binding": {"source_id": "source.exact"},
        }
        prepare = Mock(return_value=result)
        acquired, cancelled, progress, finalized = Mock(), Mock(return_value=False), Mock(), Mock()
        forbidden = Mock(side_effect=AssertionError("Recovery preparation attempted scientific Epoch checkpointing"))
        facade = SimpleNamespace(
            prepare_recovery_source=prepare, current_epoch=forbidden,
            execute_semantic_operation=forbidden, execute_participant_semantic_operation=forbidden,
        )
        with patch.object(TOOL, "_read_owner_release_commit", return_value="a" * 40), patch.object(
            TOOL.MissionInterface, "open", return_value=facade
        ) as opened, patch.object(
            TOOL.MissionInterface, "open_read_setup", side_effect=AssertionError("Source preparation used read setup")
        ), patch.object(TOOL, "_validate_current_epoch_causality", side_effect=forbidden):
            actual = TOOL._dispatch_host_bridge_attempt(
                workspace_root="/fixture/selected-workspace", project_id="project.rh", mission_id="mission.rh",
                action="prepare_recovery_source", payload={"request": RECOVERY_REQUEST},
                recovery_source_acquired=acquired, recovery_source_finalized=finalized,
                checkpoint_source_cancelled=cancelled, checkpoint_source_progress=progress,
                checkpoint_source_acquired=forbidden, checkpoint_source_finalized=forbidden,
            )
        self.assertEqual(actual, result)
        opened.assert_called_once_with("/fixture/selected-workspace", "project.rh", "mission.rh")
        prepare.assert_called_once_with(
            RECOVERY_REQUEST, recovery_source_acquired=acquired, recovery_source_finalized=finalized,
            recovery_source_cancelled=cancelled, recovery_source_progress=progress,
        )
        forbidden.assert_not_called()

    def test_recovery_rejection_before_acquisition_is_not_retried_or_treated_as_a_checkpoint(self):
        denied = TOOL.MissionInterfaceError("recovery_source_binding_changed", "The selected release changed before acquisition.")
        prepare = Mock(side_effect=denied)
        acquired = Mock()
        with patch.object(TOOL, "_read_owner_release_commit", return_value="a" * 40), patch.object(TOOL.MissionInterface, "open", return_value=SimpleNamespace(
            prepare_recovery_source=prepare
        )) as opened, patch.object(
            TOOL, "_validate_current_epoch_causality", side_effect=AssertionError("old Epoch authority")
        ), self.assertRaises(TOOL.MissionInterfaceError) as raised:
            TOOL._run_validated_host_bridge(
                workspace_root="/fixture/selected-workspace", project_id="project.rh", mission_id="mission.rh",
                action="prepare_recovery_source", payload={"request": RECOVERY_REQUEST}, warnings=None,
                recovery_source_acquired=acquired,
            )
        self.assertIs(raised.exception, denied)
        opened.assert_called_once()
        prepare.assert_called_once_with(RECOVERY_REQUEST, recovery_source_acquired=acquired)
        acquired.assert_not_called()

    def test_private_workspace_identity_and_scoped_communication_reads_stay_distinct(self):
        self.assertEqual(_parse("read_organization", {"request": {"mode": "workspace_binding"}})[0], "read_organization")
        with self.assertRaises(TOOL.MissionInterfaceError):
            _parse("read_organization", {"request": {"mode": "workspace_binding"}, "binding": PARTICIPANT})
        for effect in ("communicate", "attention", "inspect"):
            request = {"mode": "authorize_communication", "kind": "participant", "id": "participant.other", "effect": effect}
            self.assertEqual(_parse("read_organization", {"request": request, "binding": PARTICIPANT})[1]["request"], request)
            with self.assertRaises(TOOL.MissionInterfaceError):
                _parse("read_organization", {"request": request})
        for request in (
            {"mode": "list", "effect": "attention"},
            {"mode": "authorize_communication", "kind": "participant", "id": "participant.other", "effect": "cancel"},
            {"mode": "authorize_communication", "kind": "participant", "id": "participant.other", "effect": "attention", "revision": 1},
        ):
            with self.subTest(request=request), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("read_organization", {"request": request, "binding": PARTICIPANT})

    def test_role1_correspondence_forwards_the_sender_and_keeps_outcome_reads_host_only(self):
        address = {"mode": "authorize_communication", "kind": "responsibility", "id": "mission.rh.role1"}
        send = {**address, "effect": "communicate", "include_formal_correspondence": True}
        original = {"sender": PARTICIPANT, "sent_at": "2026-12-01T16:47:13.307Z"}
        outcome = {"mode": "formal_correspondence_outcome", "correspondence": original}
        for request, binding in (
            (send, PARTICIPANT),
            ({**address, "effect": "inspect"}, PARTICIPANT),
            (outcome, None),
            ({**outcome, "correspondence": {**original, "scope": {"project_commit": 17}}}, None),
        ):
            payload = {"request": request, **({"binding": binding} if binding else {})}
            owner = Mock()
            owner.read_organization.return_value = {"mission_id": "mission.rh"}
            with self.subTest(request=request), patch.object(TOOL.MissionInterface, "open_read_setup", return_value=nullcontext(owner)):
                action, parsed = _parse("read_organization", payload)
                self.assertEqual(parsed, payload)
                self.assertEqual(_dispatch(action, parsed), {"mission_id": "mission.rh"})
                owner.read_organization.assert_called_once_with(request, binding=binding)

        for payload in (
            {"request": send},
            *({"request": {**send, "include_formal_correspondence": flag}, "binding": PARTICIPANT} for flag in (False, 1, "true")),
            *({"request": {**send, "effect": effect}, "binding": PARTICIPANT} for effect in ("inspect", "attention")),
            {"request": {"mode": "list", "include_formal_correspondence": True}, "binding": PARTICIPANT},
            {"request": {**send, "correspondence": original}, "binding": PARTICIPANT},
            {"request": outcome, "binding": PARTICIPANT},
            {"request": {**outcome, "id": "another"}},
            {"request": {"mode": "inspect", "correspondence": original}, "binding": PARTICIPANT},
            {"request": {**outcome, "correspondence": {"sent_at": original["sent_at"]}}},
            {"request": {**outcome, "correspondence": {**original, "sender": {"participant_id": "unbound"}}}},
            {"request": {**outcome, "correspondence": {**original, "scope": "unbound"}}},
        ):
            with self.subTest(payload=payload), self.assertRaises(TOOL.MissionInterfaceError) as raised:
                _parse("read_organization", payload)
            self.assertEqual(raised.exception.code, "mission_host_bridge_request_invalid")

    def test_recovery_source_rejects_wrong_installed_release_before_opening_workspace(self):
        for action in ("prepare_recovery_source", "read_recovery_source", "reconcile_recovery_source"):
            with self.subTest(action=action), patch.object(TOOL, "_read_owner_release_commit", return_value="b" * 40), patch.object(
                TOOL.MissionInterface, "open"
            ) as opened, patch.object(TOOL.MissionInterface, "open_read_setup") as read_opened, self.assertRaises(
                TOOL.MissionInterfaceError
            ) as raised:
                _dispatch(action, {"request": RECOVERY_REQUEST})
            self.assertEqual(raised.exception.code, "mission_host_bridge_binding_mismatch")
            opened.assert_not_called()
            read_opened.assert_not_called()

    def test_organization_inspection_filter_names_exact_subject_without_changing_authenticated_actor(self):
        request = {"mode": "inspect", "participant_id": "participant.other"}
        _, parsed = _parse("read_organization", {"request": request, "binding": PARTICIPANT})
        self.assertEqual(parsed["request"], request)
        self.assertEqual(parsed["binding"], PARTICIPANT)
        for request in (
            *[{"mode": mode, "participant_id": "participant.other"} for mode in ("read", "list", "usage", "workspace_binding")],
            *[{"mode": "inspect", "participant_id": value} for value in ("", " ", None, False, 3, [], {})],
            {"mode": "inspect", "participant_id": "participant.other", "source_path": "/caller/path"},
            {"mode": "inspect", "participant_id": "participant.other", "path": "/caller/path"},
        ):
            with self.subTest(request=request), self.assertRaises(TOOL.MissionInterfaceError):
                _parse("read_organization", {"request": request, "binding": PARTICIPANT})

    def test_source_reconciliation_uses_same_closed_original_request_without_new_source_or_actor_inputs(self):
        action, parsed = _parse("reconcile_recovery_source", {"request": RECOVERY_REQUEST})
        self.assertEqual(action, "reconcile_recovery_source")
        self.assertEqual(parsed, {"request": RECOVERY_REQUEST})
        self.assertEqual(_parse("reconcile_recovery_source", {
            "request": {**RECOVERY_REQUEST, "protected_cut": None},
        })[1]["request"]["protected_cut"], None)
        invalid_payloads = (
            {"request": RECOVERY_REQUEST, "binding": PARTICIPANT},
            {"request": RECOVERY_REQUEST, "retry": True},
            {"request": RECOVERY_REQUEST, "checkpoint": True},
            {"request": {**RECOVERY_REQUEST, "operation_id": ""}},
            {"request": {**RECOVERY_REQUEST, "mission_id": "mission.other"}},
            {"request": {**RECOVERY_REQUEST, "expected_release_sha": "building"}},
            {"request": {**RECOVERY_REQUEST, "expected_workspace_root_identity": "unknown"}},
            {"request": {**RECOVERY_REQUEST, "protected_cut": {**RECOVERY_CUT, "project_commit": True}}},
            {"request": {**RECOVERY_REQUEST, "protected_cut": {**RECOVERY_CUT, "source_path": "/some/source.db"}}},
            {"request": {**RECOVERY_REQUEST, "reset": True}},
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload), patch.object(TOOL.MissionInterface, "open") as opened, self.assertRaises(
                TOOL.MissionInterfaceError
            ):
                _parse("reconcile_recovery_source", payload)
            opened.assert_not_called()

    def test_source_reconciliation_opens_fresh_owner_without_preparing_source_or_forwarding_callbacks(self):
        terminal = {
            "operation_id": RECOVERY_REQUEST["operation_id"], "status": "safe_skip",
            "recovery_cut": RECOVERY_CUT, "failure": {"code": "fixture_source_reconciled"},
        }
        first, second = Mock(return_value=terminal), Mock(return_value=terminal)
        forbidden = Mock(side_effect=AssertionError("Reconciliation started source work or used scientific Epoch authority"))
        facades = [SimpleNamespace(
            reconcile_recovery_source=owner, prepare_recovery_source=forbidden,
            current_epoch=forbidden, execute_semantic_operation=forbidden,
        ) for owner in (first, second)]
        with patch.object(TOOL, "_read_owner_release_commit", return_value="a" * 40), patch.object(
            TOOL.MissionInterface, "open", side_effect=facades
        ) as opened, patch.object(
            TOOL.MissionInterface, "open_read_setup", side_effect=AssertionError("Reconciliation needs its effect-owning facade")
        ), patch.object(TOOL, "_validate_current_epoch_causality", side_effect=forbidden):
            for _ in range(2):
                result = TOOL._dispatch_host_bridge_attempt(
                    workspace_root="/fixture/selected-workspace", project_id="project.rh", mission_id="mission.rh",
                    action="reconcile_recovery_source", payload={"request": RECOVERY_REQUEST},
                    recovery_source_acquired=forbidden, recovery_source_finalized=forbidden,
                    checkpoint_source_acquired=forbidden, checkpoint_source_finalized=forbidden,
                    checkpoint_source_cancelled=forbidden, checkpoint_source_progress=forbidden,
                )
                self.assertEqual(result, terminal)
        self.assertEqual(opened.call_count, 2)
        first.assert_called_once_with(RECOVERY_REQUEST)
        second.assert_called_once_with(RECOVERY_REQUEST)
        forbidden.assert_not_called()

    def test_source_reconciliation_owner_error_stays_unresolved_without_automatic_prepare_or_retry(self):
        failure = TOOL.MissionInterfaceError("recovery_source_outcome_unverified", "Original outcome remains unresolved.")
        reconcile = Mock(side_effect=failure)
        prepare = Mock(side_effect=AssertionError("Reconciliation must not prepare another source"))
        with patch.object(TOOL, "_read_owner_release_commit", return_value="a" * 40), patch.object(
            TOOL.MissionInterface, "open", return_value=SimpleNamespace(
                reconcile_recovery_source=reconcile, prepare_recovery_source=prepare,
            )
        ) as opened, self.assertRaises(TOOL.MissionInterfaceError) as raised:
            TOOL._run_validated_host_bridge(
                workspace_root="/fixture/selected-workspace", project_id="project.rh", mission_id="mission.rh",
                action="reconcile_recovery_source", payload={"request": RECOVERY_REQUEST}, warnings=None,
            )
        self.assertIs(raised.exception, failure)
        opened.assert_called_once()
        reconcile.assert_called_once_with(RECOVERY_REQUEST)
        prepare.assert_not_called()

    def test_stopped_schema13_prepare_returns_store_request_without_applying_transition(self):
        request = _stopped_request(prepare=True)
        arguments = TOOL._parser().parse_args([
            "owner-prepare-stopped-schema13-transition", "--request", "/fixture/request.json",
        ])
        events = []
        prepared = copy.deepcopy(STOPPED_TRANSITION)
        prepare = Mock(side_effect=lambda **_options: (events.append("prepared"), prepared)[1])
        transition = Mock(side_effect=AssertionError("Preparation must not apply a transition"))
        store = SimpleNamespace(prepare_stopped_schema13_transition=prepare, transition_stopped_schema13=transition)
        lease = SimpleNamespace(assert_held=Mock(side_effect=lambda: events.append("lease_rechecked")))
        with patch.object(TOOL, "_read_request", return_value=request) as read, patch.object(
            TOOL, "_stopped_owner_store", return_value=(store, lease)
        ) as owner:
            self.assertEqual(TOOL._run_owner_stopped_schema13(arguments, STOPPED_OPTIONS, prepare=True), prepared)
        read.assert_called_once_with("/fixture/request.json")
        owner.assert_called_once_with(STOPPED_OPTIONS, request, label="stopped schema13")
        prepare.assert_called_once_with(mission_id="mission.rh", operation_id="schema13.original", attempt_id="schema13.attempt.original")
        transition.assert_not_called()
        self.assertEqual(events, ["prepared", "lease_rechecked"])

    def test_stopped_schema13_apply_and_verify_preserve_exact_mode_request_and_result(self):
        arguments = TOOL._parser().parse_args([
            "owner-transition-stopped-schema13", "--request", "/fixture/request.json",
        ])
        for mode in ("apply_or_verify", "verify"):
            with self.subTest(mode=mode):
                request = _stopped_request(prepare=False, mode=mode)
                original = copy.deepcopy(request)
                result = {"status": "applied" if mode == "apply_or_verify" else "verified", "operation_id": "schema13.original"}
                transition = Mock(return_value=result)
                prepare = Mock(side_effect=AssertionError("Applying or verifying must not prepare a new request"))
                store = SimpleNamespace(prepare_stopped_schema13_transition=prepare, transition_stopped_schema13=transition)
                lease = SimpleNamespace(assert_held=Mock())
                with patch.object(TOOL, "_read_request", return_value=request), patch.object(
                    TOOL, "_stopped_owner_store", return_value=(store, lease)
                ) as owner:
                    self.assertEqual(TOOL._run_owner_stopped_schema13(arguments, STOPPED_OPTIONS, prepare=False), result)
                owner.assert_called_once_with(STOPPED_OPTIONS, original, label="stopped schema13")
                transition.assert_called_once_with(request=STOPPED_TRANSITION, mode=mode)
                prepare.assert_not_called()
                lease.assert_held.assert_called_once_with()
                self.assertEqual(request, original)

    def test_stopped_schema13_invalid_shape_mode_or_selected_owner_never_reaches_store(self):
        arguments = SimpleNamespace(request="/fixture/request.json")
        prepare = _stopped_request(prepare=True)
        apply = _stopped_request(prepare=False)
        candidates = [
            (True, {**prepare, "schema_version": apply["schema_version"]}),
            (False, {**apply, "schema_version": prepare["schema_version"]}),
            (True, {**prepare, "mode": "apply_or_verify"}),
            (False, {**apply, "retry": True}),
            (True, {key: value for key, value in prepare.items() if key != "runtime_lease"}),
            (False, {key: value for key, value in apply.items() if key != "target_release_sha"}),
            *[(True, {**prepare, key: value}) for key in ("operation_id", "attempt_id") for value in ("", " ", None, 7)],
            *[(False, {**apply, "mode": value}) for value in ("apply", "retry", "", None, True)],
            (False, {**apply, "transition_request": []}),
            *[(False, {**apply, "transition_request": {**STOPPED_TRANSITION, key: value}})
              for key, value in (("schema", "another.schema"), ("project_id", "project.other"), ("mission_id", "mission.other"))],
        ]
        for preparing, request in candidates:
            with self.subTest(prepare=preparing, request=request), patch.object(
                TOOL, "_read_request", return_value=request
            ), patch.object(TOOL, "_stopped_owner_store") as owner:
                with self.assertRaises((ValueError, TOOL.MissionInterfaceError)):
                    TOOL._run_owner_stopped_schema13(arguments, STOPPED_OPTIONS, prepare=preparing)
                owner.assert_not_called()
        for key in STOPPED_OPTIONS:
            with self.subTest(missing_selector=key), patch.object(TOOL, "_read_request", return_value=prepare), patch.object(
                TOOL, "_stopped_owner_store"
            ) as owner, self.assertRaises(ValueError):
                TOOL._run_owner_stopped_schema13(arguments, {**STOPPED_OPTIONS, key: None}, prepare=True)
            owner.assert_not_called()

    def test_stopped_schema13_owner_binding_failure_prevents_store_methods(self):
        failure = ValueError("Selected installed release or held Host lease changed")
        prepare, transition = Mock(), Mock()
        for preparing in (True, False):
            request = _stopped_request(prepare=preparing)
            with self.subTest(prepare=preparing), patch.object(TOOL, "_read_request", return_value=request), patch.object(
                TOOL, "_stopped_owner_store", side_effect=failure
            ) as owner, patch.object(TOOL.WorkspaceStore, "prepare_stopped_schema13_transition", prepare), patch.object(
                TOOL.WorkspaceStore, "transition_stopped_schema13", transition
            ), self.assertRaises(ValueError) as raised:
                TOOL._run_owner_stopped_schema13(SimpleNamespace(request="/fixture/request.json"), STOPPED_OPTIONS, prepare=preparing)
            self.assertIs(raised.exception, failure)
            owner.assert_called_once_with(STOPPED_OPTIONS, request, label="stopped schema13")
        prepare.assert_not_called()
        transition.assert_not_called()

    def test_stopped_schema13_lost_reply_or_final_lease_failure_never_repeats_transition(self):
        from systems.workstation_control.ops.rh_mission_selection import SelectionError

        request = _stopped_request(prepare=False)
        for failure_stage in ("store_reply", "final_lease"):
            with self.subTest(failure_stage=failure_stage):
                failure = TimeoutError("Original result is unknown") if failure_stage == "store_reply" else SelectionError("Host lease changed after original operation")
                transition = Mock(side_effect=failure) if failure_stage == "store_reply" else Mock(return_value={"status": "applied"})
                prepare = Mock(side_effect=AssertionError("Unknown outcome must not prepare another operation"))
                lease = SimpleNamespace(assert_held=Mock(side_effect=failure if failure_stage == "final_lease" else None))
                store = SimpleNamespace(prepare_stopped_schema13_transition=prepare, transition_stopped_schema13=transition)
                with patch.object(TOOL, "_read_request", return_value=request), patch.object(
                    TOOL, "_stopped_owner_store", return_value=(store, lease)
                ) as owner, self.assertRaises(TimeoutError if failure_stage == "store_reply" else ValueError) as raised:
                    TOOL._run_owner_stopped_schema13(SimpleNamespace(request="/fixture/request.json"), STOPPED_OPTIONS, prepare=False)
                if failure_stage == "store_reply":
                    self.assertIs(raised.exception, failure)
                else:
                    self.assertIs(raised.exception.__cause__, failure)
                    self.assertIn("reconcile the exact original operation", str(raised.exception))
                owner.assert_called_once_with(STOPPED_OPTIONS, request, label="stopped schema13")
                transition.assert_called_once_with(request=STOPPED_TRANSITION, mode="apply_or_verify")
                prepare.assert_not_called()
                self.assertEqual(lease.assert_held.call_count, 0 if failure_stage == "store_reply" else 1)


if __name__ == "__main__":
    unittest.main()
