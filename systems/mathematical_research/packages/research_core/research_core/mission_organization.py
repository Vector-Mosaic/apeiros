"""Continuing Mission responsibility and effect-time authorization.

This owner derives closed changes from Store-authenticated current records. It
does no I/O, starts no participant and makes no mathematical judgment. The Store
must derive and commit a change in its one transaction; a prior successful call
to this module is not a reusable authorization. Original-operation replay belongs
to the command journal, before derivation, rather than recreating these effects.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Any, Callable, Iterator, Mapping

from .json_support import canonical_json_bytes
from .mission_owner import FINITE_EVIDENCE_MISSION_PURPOSE, LEGACY_MISSION_PURPOSE
from .research_model import deep_freeze, deep_thaw


ORGANIZATION_SCHEMA_VERSION = 1
# Role1 follows the effective Mission purpose across revisions. Its native
# Goal and organizational mandate must not install an older copy as a second
# instruction. Independently selected mandates remain their owners' decisions.
ROLE1_MISSION_MANDATE = (
    "Direct Mission-wide mathematical research under the current Mission objective, "
    "proof standard, non-goals and closeout conditions in the shared Mission Store. "
    "Apply the release-bound Role1 instructions."
)
_BOOTSTRAP_SUFFIX = "\nCurrent Mission purpose and inherited scientific position remain owned by the shared Mission; apply the release-bound Role1 instructions."
GENERATED_ROLE1_MANDATES = frozenset(
    purpose["objective"] + _BOOTSTRAP_SUFFIX
    for purpose in (LEGACY_MISSION_PURPOSE, FINITE_EVIDENCE_MISSION_PURPOSE)
)
ORGANIZATION_KINDS = frozenset({"responsibility", "assignment", "participant", "launch", "maintenance_grant"})
_COMMON = {"schema_version", "mission_id", "record_kind", "record_id"}
_KEYS = {
    "responsibility": {"role", "parent_responsibility_id", "mandate", "lifecycle", "current_holder_participant_id", "holder_generation", "routine_succession", "maintenance_scopes", "created_by", "last_direction_by", "reason"},
    "assignment": {"responsibility_id", "parent_assignment_id", "role", "formal_scope", "instructions", "lifecycle", "current_holder_participant_id", "holder_generation", "routine_succession", "created_by", "last_direction_by", "reason"},
    "participant": {"role", "responsibility_id", "assignment_id", "status", "launch_id", "execution_id", "native_thread_id", "execution_state", "created_by"},
    "launch": {"target_kind", "target_id", "participant_id", "purpose", "state", "dispatch_id", "dispatch_target_revision", "execution_id", "native_thread_id", "created_by", "failure"},
    "maintenance_grant": {"grantee_kind", "grantee_id", "scope", "lifecycle", "issuer_participant_id", "issuer_responsibility_id", "reason"},
}
_FORMAL_ROLES = {"candidate_a1_reviewer", "admission_reviewer", "admitter"}
_ASSIGNMENT_ROLES = {"researcher", "helper", "advisory", "closeout"} | _FORMAL_ROLES
_ROLES = {"role1", "executive"} | _ASSIGNMENT_ROLES
_TARGET_KINDS = {"responsibility", "assignment"}
_INITIAL_CONTEXTS = {"inherited", "formulate_first"}
_OPENING_FIELDS = {"initial_context", "opening_preview_sha256"}
_SUPERVISION_FIELDS = {
    "source_responsibility_id", "destination_responsibility_id",
    "source_participant_id", "destination_participant_id", "operation_id",
    "assignment_revision", "assignment_payload_digest", "obligations", "shared_work", "reason",
}
_SUPERVISION_ASSIGNMENT_INPUTS = {
    "assignment_id", "expected_revision", "expected_payload_digest", "obligations", "shared_work", "reason",
}
_SUPERVISION_INPUTS = _SUPERVISION_ASSIGNMENT_INPUTS | {
    "source_responsibility_id", "expected_source_revision", "expected_source_payload_digest",
    "destination_responsibility_id", "expected_destination_revision", "expected_destination_payload_digest",
}
HOST_SUPERVISION_OPERATIONS = frozenset({"provision_supervisor", "balance_supervision"})
# The operator reviewed one exact set of historical directions. Only its
# canonical input digest belongs in source. The text stays in Mission custody.
_COLLATZ_COORDINATION_SHA256 = "2ce795b500bb5918d285b830342cf4ee51fec50939cfc6d1277c2521320cb8be"
_COLLATZ_COORDINATION_REASON = (
    "Operator correction of obsolete coordination and reporting directions. "
    "Scientific work and supervision are unchanged."
)
_TEAM_PREFIXES = {"responsibility_id": "inv.apeiros.team.", "participant_id": "p.apeiros.team.",
                  "launch_id": "launch.apeiros.team."}
_TEAM_MANDATE = (
    "Pursue the same Mission objective and proof standard. Receive intact research teams and preserve "
    "their obligations, independent openings and ongoing calculations. Exercise scientific judgment "
    "and follow through on local decisions. Coordinate directly across investigations. Bring matters "
    "requiring wider judgment, urgent risks, serious disagreement and formal alerts to Role1. "
    "Placement alone supplies no mathematical direction."
)
_HOST_OPERATIONS = HOST_SUPERVISION_OPERATIONS | {
    "bootstrap", "reconcile_role1_mandate", "reconcile_collatz_coordination", "establish_closeout", "authorize_dispatch",
    "bind_materialization", "report_execution", "report_launch_failure",
}
_INPUT_KEYS = {
    "bootstrap": {"participant_id", "launch_id", "maintenance_scopes"},
    "reconcile_role1_mandate": {"expected_revision", "expected_payload_digest"},
    "reconcile_collatz_coordination": {"project_id", "mission_id", "entries"},
    "establish_closeout": {"participant_id", "launch_id", "admitted_result_digest"},
    "establish_investigation": {"investigation_id", "mandate", "participant_id", "launch_id", "maintenance_scopes", "routine_succession"},
    "revise_investigation": {"investigation_id", "expected_revision", "expected_payload_digest", "mandate", "reason"},
    "commission_a1_review": {"candidate_id", "revisions"},
    "assign_work": {"assignment_id", "responsibility_id", "parent_assignment_id", "role", "instructions", "participant_id", "launch_id", "routine_succession"},
    "revise_assignment": {"assignment_id", "expected_revision", "expected_payload_digest", "instructions", "reason"},
    "set_work_state": {"target_kind", "target_id", "expected_revision", "expected_payload_digest", "state", "reason"},
    "prepare_successor": {"target_kind", "target_id", "expected_revision", "expected_payload_digest", "participant_id", "launch_id"},
    "transfer_responsibility": {"target_kind", "target_id", "expected_revision", "expected_payload_digest", "expected_holder_participant_id", "successor_participant_id"},
    "transfer_supervision": _SUPERVISION_INPUTS,
    "balance_supervision": _SUPERVISION_INPUTS,
    "provision_supervisor": set(_TEAM_PREFIXES),
    "authorize_dispatch": {"launch_id", "expected_revision", "expected_payload_digest", "dispatch_id"},
    "bind_materialization": {"launch_id", "dispatch_id", "execution_id", "native_thread_id"},
    "report_launch_failure": {"launch_id", "expected_revision", "expected_payload_digest", "noncreation_established", "failure"},
    "report_execution": {"participant_id", "execution_id", "native_thread_id", "execution_state"},
    "grant_maintenance": {"grant_id", "grantee_kind", "grantee_id", "scope", "reason"},
    "revoke_maintenance": {"grant_id", "expected_revision", "expected_payload_digest", "reason"},
}
ORGANIZATION_OPERATIONS = tuple(_INPUT_KEYS)
_OPTIONAL_INPUT_KEYS = {
    "bootstrap": {"mandate"},
    "establish_investigation": _OPENING_FIELDS,
    "assign_work": {"formal_scope"} | _OPENING_FIELDS,
    "revise_assignment": {"formal_scope"},
    "prepare_successor": {"opening_note"},
    "transfer_supervision": {"additional_assignments"},
    "balance_supervision": {"additional_assignments"},
}


class OrganizationError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class ResearcherDirectionDenied(OrganizationError):
    """A current director cannot take this particular researcher decision."""
    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__("mission_organization_permission_denied", message)


class OrganizationPreconditionConflict(OrganizationError):
    """A failed consistency check. Only the read-only caller can attest non-dispatch."""
    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__("mission_organization_conflict", message)


def _fail(code: str, message: str) -> None:
    raise OrganizationError(code, message)


def _closed(value: Any, keys: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != keys:
        _fail("mission_organization_invalid", f"{label} has the wrong closed shape")
    return deep_thaw(value)


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail("mission_organization_invalid", f"{label} must be nonempty text")
    return value


def _optional_text(value: Any, label: str) -> str | None:
    return None if value is None else _text(value, label)


def _positive(value: Any, label: str) -> int:
    if type(value) is not int or value < 1:
        _fail("mission_organization_invalid", f"{label} must be a positive integer")
    return value


def _boolean(value: Any, label: str) -> bool:
    if type(value) is not bool:
        _fail("mission_organization_invalid", f"{label} must be boolean")
    return value


def _choice(value: Any, allowed: set[str] | frozenset[str], label: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        _fail("mission_organization_invalid", f"{label} has an unsupported value")
    return value


def _scope(value: Any) -> Mapping[str, Any]:
    result = _closed(value, {"owner_kind", "owner_id", "treatment_ids"}, "maintenance scope")
    _choice(result["owner_kind"], {"context", "context_account", "evidence", "strategy", "branch", "candidate"}, "owner_kind")
    _text(result["owner_id"], "owner_id")
    treatments = result["treatment_ids"]
    if treatments is not None:
        if result["owner_kind"] != "context" or not isinstance(treatments, (list, tuple)) or not treatments:
            _fail("mission_organization_invalid", "treatment scope requires nonempty Context treatment identities")
        if any(not isinstance(item, str) or not item for item in treatments) or len(set(treatments)) != len(treatments):
            _fail("mission_organization_invalid", "treatment identities must be unique nonempty strings")
    return deep_freeze(result)


def _scopes(value: Any) -> tuple[Mapping[str, Any], ...]:
    if not isinstance(value, (tuple, list)):
        _fail("mission_organization_invalid", "maintenance_scopes must be a sequence")
    result = tuple(_scope(item) for item in value)
    if len({canonical_json_bytes(item) for item in result}) != len(result):
        _fail("mission_organization_invalid", "maintenance_scopes repeat a scope")
    return result


def validate_organization_document(document: Mapping[str, Any]) -> Mapping[str, Any]:
    kind = document.get("record_kind") if isinstance(document, Mapping) else None
    _choice(kind, ORGANIZATION_KINDS, "record_kind")
    keys = _COMMON | _KEYS[kind]
    if kind == "assignment" and "supervision" in document:
        # Pre-transfer assignments retain their original signed shape.
        keys.add("supervision")
    if kind == "launch" and document.get("purpose") == "succession" and "opening_note" in document:
        keys.add("opening_note")
    if kind == "launch" and document.get("purpose") == "initial":
        # Keep the exact closed shape and digest of launches predating this choice.
        keys.update(_OPENING_FIELDS.intersection(document))
    value = _closed(document, keys, f"{kind} document")
    if type(value["schema_version"]) is not int or value["schema_version"] != ORGANIZATION_SCHEMA_VERSION:
        _fail("mission_organization_invalid", "unsupported organization schema")
    _text(value["mission_id"], "mission_id")
    _text(value["record_id"], "record_id")
    if kind == "responsibility":
        _choice(value["role"], {"role1", "investigation"}, "responsibility role")
        _optional_text(value["parent_responsibility_id"], "parent responsibility")
        if (value["role"] == "role1") != (value["parent_responsibility_id"] is None):
            _fail("mission_organization_invalid", "only Role1 has no parent responsibility")
        if value["role"] == "role1" and value["record_id"] != role1_responsibility_id(value["mission_id"]):
            _fail("mission_organization_invalid", "Role1 identity differs from the Mission")
        _text(value["mandate"], "mandate")
        _choice(value["lifecycle"], {"active", "suspended", "closed"}, "lifecycle")
        value["maintenance_scopes"] = _scopes(value["maintenance_scopes"])
    elif kind == "assignment":
        _text(value["responsibility_id"], "responsibility_id")
        _optional_text(value["parent_assignment_id"], "parent_assignment_id")
        _choice(value["role"], _ASSIGNMENT_ROLES, "assignment role")
        if value["role"] in _FORMAL_ROLES:
            from .participant_formal import validate_formal_scope
            from .formal_assignment import FormalAssignmentError

            try:
                value["formal_scope"] = validate_formal_scope(value["formal_scope"])
            except (TypeError, ValueError) as exc:
                raise FormalAssignmentError("participant_formal_scope_invalid", f"invalid formal scope: {exc}") from exc
            if value["formal_scope"]["role"] != value["role"]:
                raise FormalAssignmentError("participant_formal_scope_invalid", "formal scope differs from assignment role")
        elif value["formal_scope"] is not None:
            _fail("mission_organization_invalid", "ordinary assignment cannot claim formal authority")
        if "supervision" in value:
            handoff = _closed(value["supervision"], _SUPERVISION_FIELDS, "supervision")
            _positive(handoff["assignment_revision"], "supervision assignment_revision")
            for key in _SUPERVISION_FIELDS - {"assignment_revision"}:
                _text(handoff[key], "supervision " + key)
            if (value["role"] != "researcher" or value["parent_assignment_id"] is not None
                    or handoff["destination_responsibility_id"] != value["responsibility_id"]
                    or handoff["source_responsibility_id"] == value["responsibility_id"]
                    or handoff["source_participant_id"] == handoff["destination_participant_id"]
                    or not re.fullmatch(r"[0-9a-f]{64}", handoff["assignment_payload_digest"])):
                _fail("mission_organization_invalid", "supervision must identify a change on an ordinary top-level researcher")
        _text(value["instructions"], "instructions")
        _choice(value["lifecycle"], {"active", "suspended", "withdrawn", "completed"}, "lifecycle")
        if value["role"] == "closeout" and (value["parent_assignment_id"] is not None or value["routine_succession"] is not False):
            _fail("mission_organization_invalid", "end-stage closeout has no parent assignment or routine successor")
    elif kind == "participant":
        _choice(value["role"], _ROLES, "participant role")
        _text(value["responsibility_id"], "responsibility_id")
        _optional_text(value["assignment_id"], "assignment_id")
        if (value["role"] in {"role1", "executive"}) != (value["assignment_id"] is None):
            _fail("mission_organization_invalid", "participant role and assignment disagree")
        _choice(value["status"], {"pending", "preparing", "active", "retired"}, "participant status")
        _text(value["launch_id"], "launch_id")
        _choice(value["execution_state"], {"not_started", "running", "suspended", "stopped", "failed"}, "execution state")
        for key in ("execution_id", "native_thread_id"):
            _optional_text(value[key], key)
        if (value["execution_id"] is None) != (value["native_thread_id"] is None):
            _fail("mission_organization_invalid", "execution identity and native thread travel together")
    elif kind == "launch":
        _choice(value["target_kind"], _TARGET_KINDS, "launch target_kind")
        _text(value["target_id"], "target_id")
        _text(value["participant_id"], "participant_id")
        _choice(value["purpose"], {"initial", "succession"}, "launch purpose")
        if "opening_note" in value:
            _text(value["opening_note"], "opening_note")
        if _OPENING_FIELDS.intersection(value):
            if value["target_kind"] == "responsibility" and value["target_id"] == role1_responsibility_id(value["mission_id"]):
                _fail("mission_organization_invalid", "Role1 always inherits Mission obligations")
            if "initial_context" in value:
                _choice(value["initial_context"], _INITIAL_CONTEXTS, "initial_context")
            if "opening_preview_sha256" in value and not re.fullmatch(
                    r"[0-9a-f]{64}", _text(value["opening_preview_sha256"], "opening_preview_sha256")):
                _fail("mission_organization_invalid", "opening_preview_sha256 must be a lowercase SHA256")
        _choice(value["state"], {"authorized", "dispatched", "materialized", "failed", "cancelled"}, "launch state")
        for key in ("dispatch_id", "execution_id", "native_thread_id", "failure"):
            _optional_text(value[key], key)
        if value["dispatch_target_revision"] is not None:
            _positive(value["dispatch_target_revision"], "dispatch_target_revision")
        if value["state"] in {"dispatched", "materialized"} and (value["dispatch_id"] is None or value["dispatch_target_revision"] is None):
            _fail("mission_organization_invalid", "dispatched launch requires exact dispatch binding")
        if value["state"] == "materialized" and (value["execution_id"] is None or value["native_thread_id"] is None):
            _fail("mission_organization_invalid", "materialized launch requires exact execution")
    else:
        _choice(value["grantee_kind"], {"participant", "responsibility", "assignment"}, "grantee_kind")
        _text(value["grantee_id"], "grantee_id")
        value["scope"] = _scope(value["scope"])
        _choice(value["lifecycle"], {"active", "revoked"}, "grant lifecycle")
        _text(value["issuer_participant_id"], "issuer_participant_id")
        _text(value["issuer_responsibility_id"], "issuer_responsibility_id")
        _text(value["reason"], "reason")
    if kind in _TARGET_KINDS:
        _text(value["current_holder_participant_id"], "current holder")
        _positive(value["holder_generation"], "holder_generation")
        _boolean(value["routine_succession"], "routine_succession")
        _text(value["last_direction_by"], "last_direction_by")
        _text(value["reason"], "reason")
    if "created_by" in value:
        _text(value["created_by"], "created_by")
    return deep_freeze(value)


def organization_document_digest(document: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(validate_organization_document(document))).hexdigest()


def role1_responsibility_id(mission_id: str) -> str:
    return _text(mission_id, "mission_id") + ".role1"


def closeout_admitted_result_digest(admitted_result: Mapping[str, Any]) -> str:
    """Bind the exact result already authenticated by the canonical Store owner.

    This hash identifies an assignment; it cannot authenticate a Decision or
    replace the Store's current canonical-result verification.
    """
    if not isinstance(admitted_result, Mapping) or not admitted_result:
        _fail("mission_closeout_authority_required", "closeout requires the Store-derived admitted result")
    return hashlib.sha256(canonical_json_bytes(admitted_result)).hexdigest()


def closeout_assignment_id(mission_id: str, admitted_result: Mapping[str, Any]) -> str:
    return _text(mission_id, "mission_id") + ".closeout." + closeout_admitted_result_digest(admitted_result)


def authorize_closeout(state: OrganizationState, binding: Mapping[str, Any], admitted_result: Mapping[str, Any]) -> Mapping[str, Any]:
    """Current bounded end-stage authority, never inherited Role1 authority."""
    facts = authorize_participant(state, binding)
    _require_active(facts)
    if (facts["role"] != "closeout" or facts["assignment_id"] != closeout_assignment_id(state.mission_id, admitted_result)
            or facts["responsibility_id"] != role1_responsibility_id(state.mission_id)):
        _fail("mission_closeout_authority_required", "participant is not the exact admitted-result closeout assignee")
    return facts


@dataclass(frozen=True, slots=True)
class OrganizationState:
    mission_id: str
    records: Mapping[tuple[str, str], Mapping[str, Any]]

    def __post_init__(self) -> None:
        _text(self.mission_id, "mission_id")
        if not isinstance(self.records, Mapping):
            _fail("mission_organization_invalid", "organization records must be a keyed readback mapping")

    def read(self, kind: str, identity: str, *, optional: bool = False) -> Mapping[str, Any] | None:
        _choice(kind, ORGANIZATION_KINDS, "record kind")
        _text(identity, "record identity")
        value = self.records.get((kind, identity))
        if value is None:
            if optional:
                return None
            _fail("mission_organization_not_found", f"{kind} {identity!r} is absent")
        document = validate_organization_document(value["document"])
        if document["mission_id"] != self.mission_id or document["record_kind"] != kind or document["record_id"] != identity:
            _fail("mission_organization_integrity", "organization readback crosses its exact identity")
        _positive(value["revision"], "record revision")
        if value["payload_digest"] != organization_document_digest(document):
            _fail("mission_organization_integrity", "organization readback digest differs")
        return {**value, "document": document}


@dataclass(frozen=True, slots=True)
class OrganizationWrite:
    record_kind: str
    record_id: str
    document: Mapping[str, Any]
    expected_revision: int | None
    expected_payload_digest: str | None

    def __post_init__(self) -> None:
        document = validate_organization_document(self.document)
        if document["record_kind"] != self.record_kind or document["record_id"] != self.record_id:
            _fail("mission_organization_invalid", "write identity differs from document")
        if (self.expected_revision is None) != (self.expected_payload_digest is None):
            _fail("mission_organization_invalid", "expected revision and digest travel together")
        if self.expected_revision is not None:
            _positive(self.expected_revision, "expected_revision")
            if not isinstance(self.expected_payload_digest, str) or re.fullmatch(r"[0-9a-f]{64}", self.expected_payload_digest) is None:
                _fail("mission_organization_invalid", "expected digest must be lowercase SHA256")
        object.__setattr__(self, "document", document)


@dataclass(frozen=True, slots=True)
class OrganizationChange:
    writes: tuple[OrganizationWrite, ...]
    result: Mapping[str, Any]

    def __post_init__(self) -> None:
        if len({(item.record_kind, item.record_id) for item in self.writes}) != len(self.writes):
            _fail("mission_organization_invalid", "one operation repeats an organization target")
        object.__setattr__(self, "result", deep_freeze(self.result))


def _write(state: OrganizationState, document: Mapping[str, Any], *, new: bool = False) -> OrganizationWrite:
    kind, identity = document["record_kind"], document["record_id"]
    prior = state.read(kind, identity, optional=True)
    if new and prior is not None:
        raise OrganizationPreconditionConflict(
            "identity_in_use", "new organization identity already exists; recover the original operation")
    if not new and prior is None:
        _fail("mission_organization_not_found", "cannot revise an absent organization record")
    return OrganizationWrite(kind, identity, document, None if prior is None else prior["revision"], None if prior is None else prior["payload_digest"])


def _document(organization: OrganizationState, kind: str, identity: str, **fields: Any) -> dict[str, Any]:
    return {"schema_version": ORGANIZATION_SCHEMA_VERSION, "mission_id": organization.mission_id, "record_kind": kind, "record_id": identity, **fields}


def _expected(record: Mapping[str, Any], value: Mapping[str, Any]) -> None:
    _positive(value["expected_revision"], "expected_revision")
    if not isinstance(value["expected_payload_digest"], str) or re.fullmatch(r"[0-9a-f]{64}", value["expected_payload_digest"]) is None:
        _fail("mission_organization_invalid", "expected digest must be lowercase SHA256")
    if record["revision"] != value["expected_revision"] or record["payload_digest"] != value["expected_payload_digest"]:
        raise OrganizationPreconditionConflict(
            "stale_target", "the relevant organization revision changed; reconcile before a new decision")


def _target(state: OrganizationState, kind: str, identity: str) -> Mapping[str, Any]:
    _choice(kind, _TARGET_KINDS, "target_kind")
    return state.read(kind, identity)


def _assignment_chain(state: OrganizationState, assignment_id: str) -> tuple[Mapping[str, Any], ...]:
    return _assignment_ancestry(assignment_id, lambda identity: state.read("assignment", identity))


def _assignment_ancestry(assignment_id: str, read: Callable[[str], Mapping[str, Any]]) -> tuple[Mapping[str, Any], ...]:
    """Use the same ancestry for authorized effects and the scoped organization view."""
    chain = []
    seen = set()
    while assignment_id is not None:
        if assignment_id in seen:
            _fail("mission_organization_integrity", "assignment ancestry contains a cycle")
        seen.add(assignment_id)
        record = read(assignment_id)
        chain.append(record)
        assignment_id = record["document"]["parent_assignment_id"]
    if len({record["document"]["responsibility_id"] for record in chain}) != 1:
        _fail("mission_organization_integrity", "assignment ancestry crosses continuing responsibility")
    return tuple(chain)


def _disposition(state: OrganizationState, kind: str, identity: str) -> str:
    target = _target(state, kind, identity)["document"]
    records = [target]
    if kind == "assignment":
        records = [record["document"] for record in _assignment_chain(state, identity)]
        records.append(state.read("responsibility", target["responsibility_id"])["document"])
    return _work_disposition(records)[0]


def _work_disposition(records: list[Mapping[str, Any]]) -> tuple[str, Mapping[str, Any] | None]:
    """First decisive work record, with terminal state taking precedence over suspension."""
    suspension = None
    for record in records:
        if record["lifecycle"] in {"closed", "withdrawn", "completed"}:
            return "stop", record
        if record["lifecycle"] == "suspended" and suspension is None:
            suspension = record
    return ("suspend", suspension) if suspension is not None else ("continue", None)


def pending_formal_assignment(state: OrganizationState, participant: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Identify an appointed formal worker still awaiting its original native binding."""
    if (participant["role"] not in _FORMAL_ROLES or participant["status"] != "pending"
            or participant["execution_state"] != "not_started"
            or participant["execution_id"] is not None or participant["native_thread_id"] is not None):
        return None
    assignment = state.read("assignment", participant["assignment_id"])
    target = assignment["document"]
    if (target["current_holder_participant_id"] != participant["record_id"] or target["role"] != participant["role"]
            or target["responsibility_id"] != participant["responsibility_id"]
            or _disposition(state, "assignment", target["record_id"]) != "continue"):
        return None
    launch = state.read("launch", participant["launch_id"])["document"]
    if (launch["purpose"] != "initial" or launch["target_kind"] != "assignment"
            or launch["target_id"] != target["record_id"] or launch["participant_id"] != participant["record_id"]
            or launch["state"] not in {"authorized", "dispatched"} or launch["failure"] is not None
            or launch["execution_id"] is not None or launch["native_thread_id"] is not None
            or (launch["state"] == "dispatched" and launch["dispatch_target_revision"] != assignment["revision"])):
        return None
    return assignment


def authorize_participant_custody(state: OrganizationState, binding: Mapping[str, Any]) -> Mapping[str, Any]:
    """Resolve retained native authorship, including a retired creator.

    This permits no new direction or scientific maintenance. The custody owner
    must still bind the original operation and bytes; a matching old identity is
    not permission to invent a new contribution after its work was withdrawn.
    """
    bound = _closed(binding, {"participant_id", "execution_id", "native_thread_id"}, "participant binding")
    for key, value in bound.items():
        _text(value, key)
    record = state.read("participant", bound["participant_id"])
    participant = record["document"]
    if participant["execution_id"] != bound["execution_id"] or participant["native_thread_id"] != bound["native_thread_id"]:
        _fail("mission_participant_binding_mismatch", "native execution differs from the bound participant")
    return deep_freeze({"mission_id": state.mission_id, **bound, "role": participant["role"],
                        "responsibility_id": participant["responsibility_id"], "assignment_id": participant["assignment_id"],
                        "participant_revision": record["revision"], "participant_payload_digest": record["payload_digest"],
                        "status": participant["status"], "execution_state": participant["execution_state"]})


def authorize_participant(state: OrganizationState, binding: Mapping[str, Any]) -> Mapping[str, Any]:
    """Resolve actual native identity and current role; never trust a claimed title."""
    retained = authorize_participant_custody(state, binding)
    participant = state.read("participant", retained["participant_id"])["document"]
    if participant["status"] in {"pending", "retired"}:
        _fail("mission_participant_inactive", "participant has no active or preparatory authority")
    responsibility = state.read("responsibility", participant["responsibility_id"])
    assignment = None if participant["assignment_id"] is None else state.read("assignment", participant["assignment_id"])
    target = responsibility if assignment is None else assignment
    current = target["document"]["current_holder_participant_id"] == retained["participant_id"]
    if participant["status"] == "active" and not current:
        _fail("mission_participant_authority_expired", "participant no longer holds its continuing work")
    return deep_freeze({
        **retained,
        "responsibility_revision": responsibility["revision"], "responsibility_payload_digest": responsibility["payload_digest"],
        "assignment_revision": None if assignment is None else assignment["revision"],
        "assignment_payload_digest": None if assignment is None else assignment["payload_digest"],
        "formal_scope": None if assignment is None else assignment["document"]["formal_scope"],
        "current_holder": current, "preparing": participant["status"] == "preparing",
        "work_disposition": _disposition(state, target["document"]["record_kind"], target["document"]["record_id"]),
    })


def _require_active(facts: Mapping[str, Any]) -> None:
    if not facts["current_holder"] or facts["preparing"] or facts["work_disposition"] != "continue":
        _fail("mission_organization_permission_denied", "new governing work requires an effective active holder")


def _can_direct(state: OrganizationState, facts: Mapping[str, Any], kind: str, identity: str, *, self_succession: bool = False) -> bool:
    if not facts["current_holder"] or facts["preparing"]:
        return False
    if facts["role"] == "role1":
        return True
    target = _target(state, kind, identity)["document"]
    if kind == "responsibility":
        return self_succession and target["record_id"] == facts["responsibility_id"] and target["routine_succession"]
    if facts["role"] == "executive" and target["responsibility_id"] == facts["responsibility_id"]:
        return True
    if facts["assignment_id"] is not None:
        if target["record_id"] == facts["assignment_id"]:
            return self_succession and target["routine_succession"]
        return facts["assignment_id"] in {item["document"]["record_id"] for item in _assignment_chain(state, identity)[1:]}
    return False


def _governs_researcher(state: OrganizationState, target: Mapping[str, Any]) -> bool:
    """An ancestor can both stop and restore active or suspended research."""
    if target["role"] == "researcher":
        return True
    identity = target["record_id"]
    # A partial readback cannot establish absence by enumerating loaded keys.
    lookup = getattr(state.records, "assignment_subtree_candidates", None)
    if lookup is None:
        _fail("mission_organization_integrity", "changing delegated work state requires current assignment ancestry")
    identities = lookup(assignment_id=identity, responsibility_id=target["responsibility_id"])
    if identity not in identities:
        _fail("mission_organization_integrity", "assignment subtree lacks its current root")
    for key in identities:
        child = state.read("assignment", key)["document"]
        if child["role"] != "researcher" or child["responsibility_id"] != target["responsibility_id"]:
            continue
        for item in _assignment_chain(state, key):
            job = item["document"]
            # The target may itself be the only thing keeping the researcher
            # stopped. A separate terminal decision below it stays effective.
            if job["record_id"] == identity:
                return True
            if job["lifecycle"] in ("completed", "withdrawn"):
                break
    return False


def authorize_inspection(state: OrganizationState, binding: Mapping[str, Any], target_kind: str, target_id: str) -> Mapping[str, Any]:
    facts = authorize_participant(state, binding)
    target = state.read(target_kind, target_id)["document"]
    if facts["role"] == "role1":
        return facts
    if target_kind == "maintenance_grant":
        target_kind, target_id = target["grantee_kind"], target["grantee_id"]
        target = state.read(target_kind, target_id)["document"]
    if target_kind == "launch":
        target_kind, target_id = target["target_kind"], target["target_id"]
        target = state.read(target_kind, target_id)["document"]
    responsibility_id = target_id if target_kind == "responsibility" else target["responsibility_id"]
    if responsibility_id == facts["responsibility_id"]:
        if facts["role"] == "executive" or (facts["preparing"] and facts["assignment_id"] is None):
            return facts
        assignment_id = target_id if target_kind == "assignment" else target.get("assignment_id")
        if target_kind == "responsibility" or (assignment_id is not None and facts["assignment_id"] in {item["document"]["record_id"] for item in _assignment_chain(state, assignment_id)}):
            return facts
    _fail("mission_organization_permission_denied", "inspection target is outside continuing responsibility")


def authorize_communication(state: OrganizationState, binding: Mapping[str, Any], target_kind: str, target_id: str, effect: str = "communicate") -> Mapping[str, Any]:
    """Separate a direct exchange from direction or attention-state control.

    Communication may carry arguments or questions across investigation lines.
    It does not authorize a change in the recipient's work or declare that an
    arriving issue has been considered, disposed of, or scientifically resolved.
    Those effects retain their current responsible holder.
    """
    _choice(effect, {"communicate", "attention", "inspect"}, "communication effect")
    _choice(target_kind, {"responsibility", "assignment", "participant"}, "communication target")
    if effect == "inspect":
        return authorize_inspection(state, binding, target_kind, target_id)
    facts = authorize_participant(state, binding)
    if facts["role"] == "closeout":
        _fail("mission_organization_permission_denied", "end-stage assignment has no communication or attention-control authority")
    target = state.read(target_kind, target_id)["document"]
    if effect == "communicate":
        return facts
    _require_active(facts)
    if target_kind == "participant":
        if target_id == facts["participant_id"]:
            return facts
        kind = "assignment" if target["assignment_id"] is not None else "responsibility"
        identity = target["assignment_id"] or target["responsibility_id"]
    else:
        kind, identity = target_kind, target_id
    current = _target(state, kind, identity)["document"]["current_holder_participant_id"]
    if current == facts["participant_id"] or _can_direct(state, facts, kind, identity):
        return facts
    _fail("mission_organization_permission_denied", "attention disposition requires the current competent responsibility")


def personal_message_disposition(state: OrganizationState, participant_id: str) -> Mapping[str, Any] | None:
    """Report an ended personal route and any usable alternative at the same authorized read cut."""
    recipient = state.read("participant", participant_id)["document"]
    if recipient["status"] == "retired":
        reason = "recipient_retired"
    elif recipient["execution_state"] == "stopped":
        reason = "execution_stopped"
    else:
        return None

    assignment_id = recipient["assignment_id"]
    responsibility_id = recipient["responsibility_id"]
    routes = ([("assignment", assignment_id)] if assignment_id else []) + [("responsibility", responsibility_id)]
    for kind, identity in routes:
        scope = state.read(kind, identity)["document"]
        holder_id = scope["current_holder_participant_id"]
        if not holder_id or holder_id == participant_id or _disposition(state, kind, identity) != "continue":
            continue
        current = state.read("participant", holder_id, optional=True)
        if current is None:
            continue
        holder = current["document"]
        if (holder["status"] != "active" or holder["execution_state"] != "running"
                or holder["responsibility_id"] != responsibility_id
                or holder["assignment_id"] != (assignment_id if kind == "assignment" else None)):
            continue
        target = {"kind": "participant", "id": holder_id} if kind == "assignment" else {"kind": "responsibility", "id": identity}
        return {"reason": reason, "alternative": {
            "basis": "current_assignment_holder" if kind == "assignment" else "responsible_executive",
            "holder_participant_id": holder_id, "target": target}}
    return {"reason": reason}


def authorize_execution_control(state: OrganizationState, binding: Mapping[str, Any], target_participant_id: str, action: str) -> Mapping[str, Any]:
    """Authorize control through current work, independently of creator lineage.

    Reading an execution is inspection. Writing input or stopping it is an
    actual effect and requires current direction authority. A preparing holder
    may control its own bounded preparation command, not inherited work. A successor can
    control retained predecessor executions belonging to its continuing work;
    the predecessor gains no reciprocal authority from having created them.
    Host custody, exact command identity and operational restrictions remain
    additional checks at the point where the permitted effect is performed.
    """
    _choice(action, {"poll", "write", "interrupt", "terminate", "readOperation"}, "execution control action")
    target = state.read("participant", target_participant_id)["document"]
    if action in {"poll", "readOperation"}:
        facts = authorize_inspection(state, binding, "participant", target_participant_id)
    else:
        facts = authorize_participant(state, binding)
        if facts["role"] == "closeout":
            _fail("mission_organization_permission_denied", "end-stage assignment has no execution-control authority")
        own_preparation = target_participant_id == facts["participant_id"] and facts["preparing"] and facts["work_disposition"] == "continue"
        if not own_preparation:
            _require_active(facts)
        kind = "assignment" if target["assignment_id"] is not None else "responsibility"
        identity = target["assignment_id"] or target["responsibility_id"]
        current_holder = _target(state, kind, identity)["document"]["current_holder_participant_id"]
        formal_other = target["role"] in _FORMAL_ROLES and target_participant_id != facts["participant_id"] and facts["participant_id"] != current_holder and facts["role"] != "role1"
        if formal_other or not (target_participant_id == facts["participant_id"] or current_holder == facts["participant_id"] or _can_direct(state, facts, kind, identity)):
            _fail("mission_organization_permission_denied", "execution effect requires its current competent controller")
    return deep_freeze({**facts, "action": action,
                        "target_participant_id": target_participant_id,
                        "target_execution_id": target["execution_id"],
                        "target_native_thread_id": target["native_thread_id"],
                        "target_responsibility_id": target["responsibility_id"],
                        "target_assignment_id": target["assignment_id"],
                        "target_participant_status": target["status"]})


def _covers(granted: Mapping[str, Any], requested: Mapping[str, Any]) -> bool:
    same_owner = granted["owner_kind"] == requested["owner_kind"] or (granted["owner_kind"] == "context" and granted["treatment_ids"] is None and requested["owner_kind"] == "context_account")
    return (same_owner and granted["owner_id"] == requested["owner_id"]
            and (granted["treatment_ids"] is None or (requested["treatment_ids"] is not None and set(requested["treatment_ids"]).issubset(granted["treatment_ids"]))))


def _context_entrustment_scopes(mission_id: str, document: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """Project an already validated actual Context; never follow exposure links."""
    if not isinstance(document, Mapping) or document.get("mission_id") != mission_id or document.get("kind") != "first_class_context":
        _fail("mission_organization_invalid", "entrustment requires an actual Context in this Mission")
    identity = _text(document.get("context_id"), "context_id")
    version = document.get("schema_version")
    if type(version) is not int or version not in {1, 2, 3}:
        _fail("mission_organization_invalid", "entrustment requires a supported Context document")
    if version != 3:
        return (_scope({"owner_kind": "context", "owner_id": identity, "treatment_ids": None}),)
    treatments = document.get("treatments")
    if not isinstance(treatments, Mapping):
        _fail("mission_organization_invalid", "scientific Context requires its actual treatment map")
    identities = sorted(_text(identity, "treatment_id") for identity in treatments)
    scopes = [_scope({"owner_kind": "context_account", "owner_id": identity, "treatment_ids": None})]
    if identities:
        scopes.append(_scope({"owner_kind": "context", "owner_id": identity, "treatment_ids": identities}))
    return tuple(scopes)


def bootstrap_context_scopes(mission_id: str, contexts: Any) -> tuple[Mapping[str, Any], ...]:
    """Entrust only the actual selected existing Context owners to initial Role1.

    The Store supplies authenticated owner documents, not model-selected ids.
    Referenced or exposed Contexts do not become owned by following a link.
    """
    _text(mission_id, "mission_id")
    if not isinstance(contexts, (tuple, list)):
        _fail("mission_organization_invalid", "bootstrap Contexts must be a sequence")
    scopes = []
    seen = set()
    for document in contexts:
        projected = _context_entrustment_scopes(mission_id, document)
        identity = document["context_id"]
        if identity in seen:
            _fail("mission_organization_invalid", "bootstrap repeats a Context owner")
        seen.add(identity)
        scopes.extend(projected)
    return tuple(scopes)


def derive_context_entrustment(state: OrganizationState, binding: Mapping[str, Any], context_changes: Any) -> OrganizationChange:
    """Derive scoped upkeep as part of the actual scientific publication.

    The Store validates exact before/after documents and atomically commits this
    derived control projection with the scientific change. Creation entrusts its
    account and authored treatments to the continuing executive responsibility,
    never to the creator personally. Later insertion acquires only genuinely new
    treatment ids, and only for an intrinsically entrusted account. A revocable
    grant cannot be converted into permanent responsibility rights this way.
    """
    if not isinstance(context_changes, (tuple, list)):
        _fail("mission_organization_invalid", "Context changes must be a sequence")
    facts = authorize_participant(state, binding)
    responsibility_id = facts["responsibility_id"]
    result = {"responsibility_id": responsibility_id, "entrusted_contexts": []}
    if facts["role"] not in {"role1", "executive"} or not facts["current_holder"] or facts["preparing"] or facts["work_disposition"] != "continue":
        return OrganizationChange((), result)
    responsibility = state.read("responsibility", responsibility_id)["document"]
    scopes = [deep_thaw(item) for item in responsibility["maintenance_scopes"]]
    original_scopes = tuple(responsibility["maintenance_scopes"])
    seen = set()
    for item in context_changes:
        change = _closed(item, {"context_id", "before", "after"}, "actual Context change")
        identity = _text(change["context_id"], "context_id")
        if identity in seen:
            _fail("mission_organization_invalid", "publication repeats a Context owner")
        seen.add(identity)
        projected = _context_entrustment_scopes(state.mission_id, change["after"])
        if change["after"]["context_id"] != identity:
            _fail("mission_organization_invalid", "Context entrustment identity differs from its actual document")
        before = change["before"]
        additions = []
        if before is None:
            additions.extend(projected)
        else:
            _context_entrustment_scopes(state.mission_id, before)
            if before["context_id"] != identity:
                _fail("mission_organization_invalid", "Context entrustment preimage differs")
            account_scope = {"owner_kind": "context_account", "owner_id": identity, "treatment_ids": None}
            if change["after"]["schema_version"] == 3 and any(_covers(scope, account_scope) for scope in original_scopes):
                new_ids = sorted(set(change["after"]["treatments"]) - set(before.get("treatments", {})))
                if new_ids:
                    additions.append(_scope({"owner_kind": "context", "owner_id": identity, "treatment_ids": new_ids}))
        added = False
        for addition in additions:
            if any(_covers(scope, addition) for scope in scopes):
                continue
            # Consolidate this responsibility's exact treatment set without
            # swallowing existing treatments maintained under another scope.
            matching = next((scope for scope in scopes if scope["owner_kind"] == addition["owner_kind"] == "context" and scope["owner_id"] == identity and scope["treatment_ids"] is not None and addition["treatment_ids"] is not None), None)
            if matching is None:
                scopes.append(deep_thaw(addition))
            else:
                matching["treatment_ids"] = sorted(set(matching["treatment_ids"]) | set(addition["treatment_ids"]))
            added = True
        if added:
            result["entrusted_contexts"].append(identity)
    if not result["entrusted_contexts"]:
        return OrganizationChange((), result)
    document = deep_thaw(responsibility)
    document["maintenance_scopes"] = scopes
    return OrganizationChange((_write(state, document),), result)


def _applicable_grants(state: OrganizationState, facts: Mapping[str, Any],
                       grant_id: str | None = None) -> Iterator[Mapping[str, Any]]:
    """Select by actual grantee. Lookup alone confers no scientific permission."""
    if grant_id is not None:
        grant_ids = (grant_id,)
    else:
        lookup = getattr(state.records, "maintenance_grant_ids", None)
        if lookup is not None:
            grant_ids = lookup(participant_id=facts["participant_id"], responsibility_id=facts["responsibility_id"],
                               assignment_id=facts["assignment_id"], current_holder=facts["current_holder"], preparing=facts["preparing"])
        elif isinstance(state.records, dict):
            # Pure in-memory derivations have no Store index. Production's lazy
            # record view supplies the exact applicable-grantee lookup above.
            grant_ids = (identity for kind, identity in state.records if kind == "maintenance_grant")
        else:
            _fail("mission_organization_integrity", "persistent authority requires an indexed applicable-grant lookup")
    for identity in grant_ids:
        grant = state.read("maintenance_grant", identity)["document"]
        if grant["grantee_kind"] == "participant":
            if grant["grantee_id"] == facts["participant_id"]:
                yield grant
        elif facts["current_holder"] and not facts["preparing"] and grant["grantee_id"] == facts["responsibility_id" if grant["grantee_kind"] == "responsibility" else "assignment_id"]:
            yield grant


def _maintenance_scope(state: OrganizationState, facts: Mapping[str, Any], scope: Mapping[str, Any],
                       grant_id: str | None = None, *, lifecycle: str = "active") -> bool:
    if lifecycle == "active" and facts["current_holder"] and not facts["preparing"] and facts["assignment_id"] is None:
        responsibility = state.read("responsibility", facts["responsibility_id"])["document"]
        if any(_covers(item, scope) for item in responsibility["maintenance_scopes"]):
            return True
    return any(grant["lifecycle"] == lifecycle and _covers(grant["scope"], scope)
               for grant in _applicable_grants(state, facts, grant_id))


def authorize_scientific_effect(state: OrganizationState, binding: Mapping[str, Any], command_kind: str, semantic_payload: Mapping[str, Any], *, admitted_result: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    """Check concrete Store-derived effects, not model-asserted scientific truth.

    ``organization_effects`` is the validating scientific owner's projection of
    its actual writes: [{owner_kind, owner_id, treatment_ids, creation}]. A scoped
    Context update includes its actual changed treatments; an enclosing account
    or exposure change uses treatment_ids=null. The Store checks this against
    the physical command projection before calling this owner.
    """
    facts = authorize_participant(state, binding)
    if facts["role"] == "closeout":
        facts = authorize_closeout(state, binding, admitted_result)
        if command_kind != "commit_strategy_revision" or semantic_payload.get("mission_continuation") != "closeout":
            _fail("mission_scientific_permission_denied", "end-stage assignment permits only final Strategy closeout")
        # The Strategy owner and Store also verify the actual continuation and
        # current canonical result inside the write transaction.
        effects = semantic_payload.get("organization_effects")
        if (not isinstance(effects, (tuple, list)) or len(effects) != 1 or not isinstance(effects[0], Mapping)
                or effects[0].get("owner_kind") != "strategy"):
            _fail("mission_scientific_permission_denied", "closeout cannot carry another scientific effect")
        return facts
    if admitted_result is not None:
        _fail("mission_scientific_permission_denied", "canonical result permits no further ordinary research")
    if facts["work_disposition"] != "continue":
        _fail("mission_scientific_permission_denied", "substantive publication needs current continuing work")
    if command_kind in {"fence_mission_revision", "reauthorize_mission_revision", "migrate_mission_model_policy", "transition_mission_model_policy", "transition_mission_purpose", "checkpoint_executive_epoch"}:
        _fail("mission_scientific_permission_denied", "participant authority does not grant operator or old epoch control")
    formal_roles = {"commit_candidate_a1_triage_revision": "candidate_a1_reviewer",
                    "commit_complete_claim_admission_review": "admission_reviewer",
                    "commit_complete_claim_admission_decision": "admitter",
                    "commit_complete_claim_admission_case": "role1"}
    if command_kind in formal_roles:
        _require_active(facts)
        if facts["role"] != formal_roles[command_kind] or (facts["role"] != "role1" and facts["formal_scope"] is None):
            _fail("mission_scientific_permission_denied", "formal action requires its current exact assigned role")
        # The formal owner additionally checks the exact target, personal grant,
        # original session and independence; this role check cannot replace it.
        return facts
    if command_kind == "commit_formal_session_revision":
        _require_active(facts)
        # Session construction still verifies its selected request, Context,
        # source and replica bindings. It confers no A1 or Admission role.
        if facts["role"] not in {"role1", "executive", "researcher", "helper", "advisory"}:
            _fail("mission_scientific_permission_denied", "formal session publication requires assigned research work")
        return facts
    if command_kind == "commit_capture_scope_annotation_revision":
        _require_active(facts)
        source = _closed(semantic_payload.get("organization_capture_source"), {"participant_id"}, "verified capture source")
        participant_id = _optional_text(source["participant_id"], "capture source participant_id")
        origin = None if participant_id is None else state.read("participant", participant_id)["document"]
        if facts["role"] == "role1" or (facts["role"] == "executive" and origin is not None and origin["responsibility_id"] == facts["responsibility_id"]):
            return facts
        _fail("mission_scientific_permission_denied", "neutral-material exposure annotation requires the actual responsible executive")
    effects = semantic_payload.get("organization_effects")
    if command_kind == "commit_scientific_context_publication" and semantic_payload.get("semantic_noop") is True and isinstance(effects, (tuple, list)) and not effects:
        # The Store verifies that no maintained record actually changes before
        # journaling this exact acknowledgement. An empty declared list alone
        # cannot bypass permission for a nonempty physical projection.
        return facts
    if not isinstance(effects, (tuple, list)) or not effects:
        _fail("mission_scientific_permission_denied", "scientific owner must bind the actual affected record scopes")
    grant_id = semantic_payload.get("maintenance_grant_id")
    if grant_id is not None:
        _text(grant_id, "maintenance_grant_id")
    for effect in effects:
        value = _closed(effect, {"owner_kind", "owner_id", "treatment_ids", "creation"}, "scientific effect")
        _boolean(value["creation"], "creation")
        scope = _scope({key: value[key] for key in ("owner_kind", "owner_id", "treatment_ids")})
        if scope["owner_kind"] == "strategy":
            if facts["role"] != "role1" or not facts["current_holder"] or facts["preparing"]:
                _fail("mission_scientific_permission_denied", "Mission Strategy commitments belong to current Role1")
        elif value["creation"] and scope["owner_kind"] in {"evidence", "candidate", "branch"}:
            # A preparatory successor can preserve an attributed contribution.
            continue
        elif value["creation"] and scope["owner_kind"] == "context" and scope["treatment_ids"] is None and facts["role"] in {"role1", "executive"} and facts["current_holder"] and not facts["preparing"]:
            continue
        elif not _maintenance_scope(state, facts, scope, grant_id):
            # Authorship of a contribution is established by its creating
            # transaction. An inherited proof attribution or a model field
            # cannot stand in for that transaction's hosted participant.
            creator = getattr(state.records, "is_contribution_creator", None)
            if (command_kind in {"commit_candidate_revision", "commit_evidence_meaning_revision", "commit_scientific_context_publication"}
                    and scope["owner_kind"] in {"candidate", "evidence"} and not value["creation"]
                    and facts["current_holder"] and not facts["preparing"] and grant_id is None
                    and creator is not None and creator(scope["owner_kind"], scope["owner_id"], binding)
                    and not _maintenance_scope(state, facts, scope, lifecycle="revoked")):
                continue
            message = f"Revising {scope['owner_kind']} {scope['owner_id']} requires its current maintenance scope."
            if scope["owner_kind"] == "evidence":
                message += (
                    " A native helper can send the proposed revision and its sources to its parent. "
                    "The maintainer can revise the Evidence. A distinct finding can be preserved as new Evidence "
                    "with its own identity and a reference to the earlier result."
                )
            elif scope["owner_kind"] == "candidate":
                message += (
                    " Give your parent the exact Candidate revision, qualification and any Evidence reference, "
                    "or send them to the maintainer via rh_mission_message."
                )
            else:
                message += " Ask the responsible executive for that scope or pass the correction to its maintainer."
            if scope["owner_kind"] in {"evidence", "candidate"}:
                message += (
                    " Role1 or an authorized holder can use rh_mission_organization operation grant_maintenance with scope "
                    + canonical_json_bytes(scope).decode("utf-8")
                    + ". Use organization usage for_operation=grant_maintenance for the grantee and other inputs."
                )
            _fail("mission_scientific_permission_denied", message)
    return facts


def _can_formulate_first(state: OrganizationState, target: Mapping[str, Any]) -> bool:
    """Check opening obligations. This establishes neither independence nor authority."""
    if target["holder_generation"] != 1 or target["lifecycle"] != "active":
        return False
    if target["record_kind"] == "responsibility":
        if target["role"] != "investigation" or target["maintenance_scopes"]:
            return False
        responsibility_id, assignment_id = target["record_id"], None
    else:
        if target["role"] != "researcher" or target["parent_assignment_id"] is not None or target["formal_scope"] is not None:
            return False
        responsibility_id, assignment_id = target["responsibility_id"], target["record_id"]
    # An assignee can already be covered by a responsibility grant. A new
    # personal or work-specific grant may also arrive before native dispatch.
    holder = {"participant_id": target["current_holder_participant_id"],
              "responsibility_id": responsibility_id, "assignment_id": assignment_id,
              "current_holder": True, "preparing": False}
    return not any(grant["lifecycle"] == "active" for grant in _applicable_grants(state, holder))


def _opening_choice(state: OrganizationState, target: Mapping[str, Any], value: Mapping[str, Any]) -> dict[str, Any]:
    opening = {key: value[key] for key in sorted(_OPENING_FIELDS) if key in value}
    if not opening:
        return {}
    if target["role"] != "investigation" and not (target["role"] == "researcher" and target["parent_assignment_id"] is None):
        _fail("mission_organization_invalid", "Opening options require a new investigation or top-level researcher.")
    if opening.get("initial_context") == "formulate_first" and not _can_formulate_first(state, target):
        _fail("mission_organization_invalid",
              "Use inherited for existing obligations. formulate_first requires an opening without inherited maintenance.")
    return opening


def _new_participant_and_launch(state: OrganizationState, *, participant_id: str, launch_id: str, kind: str, target_id: str, responsibility_id: str, role: str, issuer: str, purpose: str,
                                opening_note: str | None = None, opening: Mapping[str, Any] | None = None) -> tuple[OrganizationWrite, OrganizationWrite]:
    participant = _document(state, "participant", participant_id, role=role, responsibility_id=responsibility_id,
                            assignment_id=target_id if kind == "assignment" else None, status="pending", launch_id=launch_id,
                            execution_id=None, native_thread_id=None, execution_state="not_started", created_by=issuer)
    launch = _document(state, "launch", launch_id, target_kind=kind, target_id=target_id, participant_id=participant_id,
                       purpose=purpose, state="authorized", dispatch_id=None, dispatch_target_revision=None,
                       execution_id=None, native_thread_id=None, created_by=issuer, failure=None)
    if opening_note is not None:
        launch["opening_note"] = opening_note
    if opening:
        launch.update(opening)
    return _write(state, participant, new=True), _write(state, launch, new=True)


def _launch_result(state: OrganizationState, launch: Mapping[str, Any], *, disposition: str | None = None) -> dict[str, Any]:
    target = _target(state, launch["target_kind"], launch["target_id"])
    document = target["document"]
    role = ("role1" if document["role"] == "role1" else "executive") if launch["target_kind"] == "responsibility" else document["role"]
    # Preserve the election on the launch. A revised or reassigned target
    # cannot use it to defer new duties. This result describes what may be
    # delivered, never what a native thread has already seen.
    opening = {key: launch[key] for key in sorted(_OPENING_FIELDS) if key in launch}
    if opening.get("initial_context") == "formulate_first" and (
            launch["purpose"] != "initial" or target["revision"] != 1
            or document["current_holder_participant_id"] != launch["participant_id"]
            or not _can_formulate_first(state, document)):
        opening["initial_context"] = "inherited"
    return {**opening, "launch_id": launch["record_id"], "participant_id": launch["participant_id"], "dispatch_id": launch["dispatch_id"],
            "target_kind": launch["target_kind"], "target_id": launch["target_id"], "role": role,
            "instructions": document["mandate"] if launch["target_kind"] == "responsibility" else document["instructions"],
            "current_target_revision": target["revision"], "disposition": disposition or _disposition(state, launch["target_kind"], launch["target_id"])}


def _materialized_member(state: OrganizationState, member: Mapping[str, Any],
                         kind: str, identity: str) -> None:
    launch = state.read("launch", member["launch_id"])["document"]
    if (launch["state"] != "materialized" or launch["target_kind"] != kind
            or launch["target_id"] != identity or launch["participant_id"] != member["record_id"]
            or member["execution_id"] is None or member["execution_id"] != launch["execution_id"]
            or member["native_thread_id"] != launch["native_thread_id"]):
        _fail("mission_organization_integrity", "supervision needs the existing exact materialized participant binding")


def _settled_office(state: OrganizationState, identity: str) -> None:
    """Preparing an executive successor does not advance the responsibility head."""
    lookup = getattr(state.records, "pending_executive_candidates", None)
    candidates = (lookup(responsibility_id=identity) if lookup is not None else
                  (key for kind, key in state.records if kind == "participant"))
    for key in candidates:
        person = state.read("participant", key)["document"]
        if (person["responsibility_id"] == identity and person["assignment_id"] is None
                and person["status"] in {"pending", "preparing"}):
            raise OrganizationPreconditionConflict(
                "succession_pending", "Resolve the executive appointment before automatic placement.")


def _active_executive(state: OrganizationState, responsibility: Mapping[str, Any], *, receiving: bool) -> str:
    identity = responsibility["record_id"]
    executive = state.read("participant", responsibility["current_holder_participant_id"])["document"]
    role1 = role1_responsibility_id(state.mission_id)
    if (responsibility["lifecycle"] != "active" or executive["status"] != "active"
            or (receiving and executive["execution_state"] != "running")):
        _fail("mission_organization_permission_denied",
              "supervision needs active responsibilities and a running receiving executive")
    if (responsibility["parent_responsibility_id"] != (None if identity == role1 else role1)
            or executive["role"] != ("role1" if identity == role1 else "executive")
            or executive["responsibility_id"] != identity or executive["assignment_id"] is not None):
        _fail("mission_organization_integrity", "supervision requires the actual executive of each responsibility")
    _materialized_member(state, executive, "responsibility", identity)
    return executive["record_id"]


def _supervision_executive(state: OrganizationState, value: Mapping[str, Any], side: str, automatic: bool) -> str:
    identity = value[side + "_responsibility_id"]
    record = state.read("responsibility", identity)
    _expected(record, {"expected_revision": value["expected_" + side + "_revision"],
                       "expected_payload_digest": value["expected_" + side + "_payload_digest"]})
    if automatic:
        if side == "destination" and record["document"]["role"] != "investigation":
            _fail("mission_organization_permission_denied", "automatic supervision requires an investigation destination")
        _settled_office(state, identity)
    return _active_executive(state, record["document"], receiving=side == "destination")


def _transfer_supervision(state: OrganizationState, issuer: str, operation_id: str,
                          value: Mapping[str, Any], *, automatic: bool) -> OrganizationChange:
    """Move intact ordinary families between the same two executives in one change.

    Both authorized routes use the same indexed family read. The Store derives
    it again in the committing transaction. Keep advances, grants, native
    bindings and lifecycle decisions under their original authors.
    """
    roots = [value]
    if "additional_assignments" in value:
        extra = value["additional_assignments"]
        if not isinstance(extra, (tuple, list)) or not extra:
            _fail("mission_organization_invalid", "additional_assignments must be a nonempty array when supplied")
        roots.extend(_closed(item, _SUPERVISION_ASSIGNMENT_INPUTS, "additional assignment") for item in extra)
    # Validate every selector before a stale read can redirect the caller to inspect the group.
    if len({_text(item["assignment_id"], "assignment_id") for item in roots}) != len(roots):
        _fail("mission_organization_invalid", "select each top-level assignment only once")
    source = _text(value["source_responsibility_id"], "source_responsibility_id")
    destination = _text(value["destination_responsibility_id"], "destination_responsibility_id")
    assignments = []
    for item in roots:
        prior = state.read("assignment", item["assignment_id"])
        _expected(prior, item)
        root = prior["document"]
        if root["role"] != "researcher" or root["parent_assignment_id"] is not None or root["lifecycle"] != "active":
            _fail("mission_organization_permission_denied", "select an active top-level researcher assignment")
        if source != root["responsibility_id"] or source == destination:
            _fail("mission_organization_invalid", "use the current responsibility and a different receiving responsibility")
        assignments.append((prior, item))
    route = {
        "source_responsibility_id": source, "destination_responsibility_id": destination,
        "source_participant_id": _supervision_executive(state, value, "source", automatic),
        "destination_participant_id": _supervision_executive(state, value, "destination", automatic),
        "operation_id": operation_id,
    }
    writes = []
    transfers = []
    for prior, item in assignments:
        handoff = {**route, "assignment_revision": prior["revision"], "assignment_payload_digest": prior["payload_digest"],
                   **{key: _text(item[key], key) for key in ("obligations", "shared_work", "reason")}}
        family, result = _supervision_family(state, issuer, item["assignment_id"], handoff)
        writes.extend(family)
        transfers.append(result)
    # OrganizationChange also rejects overlap of any descendants or participant records.
    first = transfers[0]
    if len(transfers) > 1:
        first["additional_transfers"] = transfers[1:]
    return OrganizationChange(tuple(writes), first)


def _supervision_family(state: OrganizationState, issuer: str, identity: str,
                        handoff: Mapping[str, Any]) -> tuple[list[OrganizationWrite], dict[str, Any]]:
    source, destination = handoff["source_responsibility_id"], handoff["destination_responsibility_id"]
    lookup = getattr(state.records, "supervision_members", None)
    if lookup is None:
        _fail("mission_organization_integrity", "supervision requires a complete current assignment family")
    members = lookup(assignment_id=identity)
    assignments = {key: state.read("assignment", key)["document"] for kind, key in members if kind == "assignment"}
    if identity not in assignments:
        _fail("mission_organization_integrity", "supervision family lacks its current root")
    writes = []
    for key, job in assignments.items():
        if job["role"] not in {"researcher", "helper", "advisory"} or job["formal_scope"] is not None:
            _fail("mission_organization_permission_denied", "supervision cannot move a formal or closeout assignment")
        if (job["responsibility_id"] != source
                or (key != identity and job["parent_assignment_id"] not in assignments)):
            _fail("mission_organization_integrity", "supervision cannot split an assignment family")
        updated = {**job, "responsibility_id": destination}
        if key == identity:
            updated.update(supervision=handoff, last_direction_by=issuer, reason=handoff["reason"])
        writes.append(_write(state, updated))

    holders = set()
    participants = []
    for kind, key in members:
        if kind != "participant":
            continue
        member = state.read("participant", key)["document"]
        assignment_id = member["assignment_id"]
        job = assignments.get(assignment_id)
        if job is None or member["role"] != job["role"] or member["responsibility_id"] != source:
            _fail("mission_organization_integrity", "participant is outside its assignment's supervision")
        if member["status"] in {"pending", "preparing"}:
            _fail("mission_organization_permission_denied", "resolve the existing launch or succession before regrouping")
        _materialized_member(state, member, "assignment", assignment_id)
        current = job["current_holder_participant_id"] == key
        if current != (member["status"] == "active"):
            _fail("mission_organization_integrity", "assignment must have one effective holder")
        if current:
            holders.add(assignment_id)
        # Retained predecessors follow inspection of the continuing work.
        # They remain retired. Never reassociate their prior authorship.
        writes.append(_write(state, {**member, "responsibility_id": destination}))
        participants.append(key)
    if holders != set(assignments):
        _fail("mission_organization_integrity", "supervision family lacks a current holder")
    return writes, {
        "assignment_id": identity, "previous_responsibility_id": source, "responsibility_id": destination,
        "assignment_ids": list(assignments), "participant_ids": participants,
        "previous_executive_participant_id": handoff["source_participant_id"],
        "executive_participant_id": handoff["destination_participant_id"],
        "holder_changed": False, "delivery": "not_established", "supervision": handoff,
    }


def _correct_collatz_direction(text: str, edits: Any) -> str:
    """Locate all reviewed fragments in the original text before changing any."""
    if not isinstance(edits, list) or not edits:
        _fail("mission_organization_invalid", "expected exact coordination edits")
    spans = []
    for raw in edits:
        edit = _closed(raw, {"old", "new"}, "coordination edit")
        old, new = _text(edit["old"], "old"), edit["new"]
        if not isinstance(new, str) or new == old:
            _fail("mission_organization_invalid", "expected a changed or removed coordination clause")
        start = text.find(old)
        if start < 0 or text.find(old, start + 1) >= 0:
            _fail("mission_organization_conflict", "the reviewed clause must occur exactly once")
        spans.append((start, start + len(old), new))
    parts = []
    cursor = 0
    for start, end, new in sorted(spans):
        if start < cursor:
            _fail("mission_organization_invalid", "reviewed coordination clauses overlap")
        parts.extend((text[cursor:start], new))
        cursor = end
    parts.append(text[cursor:])
    corrected = _text("".join(parts), "corrected direction")
    if corrected == text:
        _fail("mission_organization_invalid", "coordination correction left the direction unchanged")
    return corrected


def _reconcile_collatz_coordination(state: OrganizationState, operation_id: str,
                                    value: Mapping[str, Any]) -> OrganizationChange:
    """One operator-authorized batch. The journal owns replay before derivation."""
    from .mission_preparation import CHARTER_MISSIONS
    from .scientific_target import COLLATZ

    digest = hashlib.sha256(canonical_json_bytes(value)).hexdigest()
    if (operation_id != "operator.collatz.coordination.1" or digest != _COLLATZ_COORDINATION_SHA256
            or getattr(state.records, "project_id", None) != COLLATZ.project_id
            or value["project_id"] != COLLATZ.project_id or value["mission_id"] != state.mission_id
            or state.mission_id != CHARTER_MISSIONS[COLLATZ.project_id]):
        _fail("mission_organization_permission_denied", "requires the exact operator-approved Collatz coordination batch")
    if not isinstance(value["entries"], list) or not value["entries"]:
        _fail("mission_organization_invalid", "expected a nonempty coordination batch")
    writes = []
    for raw in value["entries"]:
        entry = _closed(raw, {"target_kind", "target_id", "expected_revision", "expected_payload_digest",
                              "expected_holder_participant_id", "edits", "new_payload_digest"}, "coordination target")
        kind, identity = entry["target_kind"], entry["target_id"]
        record = _target(state, kind, identity)
        _expected(record, entry)
        document = record["document"]
        if document["current_holder_participant_id"] != entry["expected_holder_participant_id"]:
            _fail("mission_organization_conflict", "the reviewed assignment or office has changed holder")
        if kind == "responsibility" and document["role"] == "investigation" and document["lifecycle"] == "active":
            field, role, office, assignment = "mandate", "executive", identity, None
        elif (kind == "assignment" and document["role"] == "researcher" and document["formal_scope"] is None
              and _disposition(state, kind, identity) in {"continue", "suspend"}):
            field, role, office, assignment = "instructions", "researcher", document["responsibility_id"], identity
        else:
            _fail("mission_organization_permission_denied", "coordination correction cannot govern this work")
        holder = state.read("participant", document["current_holder_participant_id"])["document"]
        if (holder["role"] != role or holder["status"] != "active"
                or holder["responsibility_id"] != office or holder["assignment_id"] != assignment):
            _fail("mission_organization_integrity", "the approved work differs from its current holder")
        _materialized_member(state, holder, kind, identity)
        if holder["execution_state"] != "suspended":
            _fail("mission_organization_permission_denied", "coordination correction requires suspended execution")
        corrected = {**document, field: _correct_collatz_direction(document[field], entry["edits"]),
                     "last_direction_by": "host", "reason": document["reason"] + "\n" + _COLLATZ_COORDINATION_REASON}
        if organization_document_digest(corrected) != entry["new_payload_digest"]:
            _fail("mission_organization_conflict", "result differs from the approved corrected document")
        writes.append(_write(state, corrected))
    return OrganizationChange(tuple(writes), {"manifest_sha256": digest, "updated_count": len(writes)})


def derive_organization_operation(state: OrganizationState, request: Mapping[str, Any], binding: Mapping[str, Any] | None = None, host: bool = False, *, admitted_result: Mapping[str, Any] | None = None,
                                  resolve_a1: Callable | None = None) -> OrganizationChange:
    """Derive one atomic owner change from the transaction's authenticated state."""
    parsed = _closed(request, {"operation_id", "operation", "input"}, "organization operation")
    _text(parsed["operation_id"], "operation_id")
    operation = _choice(parsed["operation"], set(_INPUT_KEYS), "operation")
    supplied = parsed["input"]
    if not isinstance(supplied, Mapping) or not _INPUT_KEYS[operation].issubset(supplied) or set(supplied) - _INPUT_KEYS[operation] - _OPTIONAL_INPUT_KEYS.get(operation, set()):
        if operation == "commission_a1_review":
            from .formal_assignment import FormalAssignmentError
            raise FormalAssignmentError("participant_formal_selection_invalid", "Supply exactly candidate_id and revisions.")
        _fail("mission_organization_invalid", f"{operation} input has the wrong closed shape")
    value = deep_thaw(supplied)
    _boolean(host, "host")
    if operation in _HOST_OPERATIONS:
        if not host or binding is not None:
            _fail("mission_organization_permission_denied", "operation requires the trusted Host path")
        facts = None
        issuer = "host"
    else:
        if host or binding is None:
            _fail("mission_organization_permission_denied", "agent effect requires its actual participant binding")
        facts = authorize_participant(state, binding)
        _require_active(facts)
        if facts["role"] == "closeout":
            _fail("mission_organization_permission_denied", "end-stage closeout has no organizational direction authority")
        issuer = facts["participant_id"]
    if operation in {"establish_investigation", "assign_work", "prepare_successor"}:
        # Existing teams remain ordinary targets. Reserve only newly minted identities.
        proposed = {"responsibility_id": value.get("investigation_id"),
                    "participant_id": value["participant_id"], "launch_id": value["launch_id"]}
        if any(isinstance(proposed[k], str) and proposed[k].startswith(prefix)
               for k, prefix in _TEAM_PREFIXES.items()):
            _fail("mission_organization_permission_denied", "Apeiros team identities are reserved for Host placement")
    writes: list[OrganizationWrite] = []
    result: dict[str, Any] = {}
    if admitted_result is not None:
        if not host or operation not in {"establish_closeout", "authorize_dispatch", "bind_materialization", "report_execution", "report_launch_failure"}:
            _fail("mission_organization_permission_denied", "canonical result permits only exact end-stage work and original execution settlement")
        if operation == "authorize_dispatch":
            launch = state.read("launch", value["launch_id"])["document"]
            if launch["target_kind"] != "assignment" or launch["target_id"] != closeout_assignment_id(state.mission_id, admitted_result):
                _fail("mission_closeout_authority_required", "canonical result cannot dispatch ordinary research")
    elif operation == "authorize_dispatch":
        launch = state.read("launch", value["launch_id"])["document"]
        participant = state.read("participant", launch["participant_id"])["document"]
        if participant["role"] == "closeout":
            _fail("mission_closeout_authority_required", "closeout dispatch requires the current admitted result")
    if operation == "reconcile_collatz_coordination":
        return _reconcile_collatz_coordination(state, parsed["operation_id"], value)
    if operation == "commission_a1_review":
        if facts["role"] != "role1" or resolve_a1 is None:
            _fail("mission_organization_permission_denied", "A1 commissioning requires current Role1 and a Store snapshot")
        assignments = []
        for direction in resolve_a1(state, parsed["operation_id"], value):
            # Reuse the normal authority, holder, assignment and launch lifecycle
            # for each independent reviewer. Only the outer operation is journaled.
            change = derive_organization_operation(state, {"operation_id": parsed["operation_id"],
                "operation": "assign_work", "input": direction}, binding=binding)
            writes.extend(change.writes)
            assignments.append({**change.result, "formal_scope": direction["formal_scope"]})
        return OrganizationChange(tuple(writes), {"assignments": assignments, "dispositions_recorded": 0})
    if operation == "establish_closeout":
        digest = closeout_admitted_result_digest(admitted_result)
        if value["admitted_result_digest"] != digest:
            _fail("mission_organization_conflict", "admitted result differs from the selected end-stage assignment")
        responsibility_id = role1_responsibility_id(state.mission_id)
        responsibility = state.read("responsibility", responsibility_id)["document"]
        if responsibility["lifecycle"] != "active":
            _fail("mission_organization_permission_denied", "end-stage assignment cannot reactivate an ended responsibility")
        identity = closeout_assignment_id(state.mission_id, admitted_result)
        document = _document(state, "assignment", identity, responsibility_id=responsibility_id,
            parent_assignment_id=None, role="closeout", formal_scope=None,
            instructions="Record the final Mission Strategy closeout warranted by the exact canonical admitted result. Native subagents remain available within this assignment and the parent's existing permissions to read, check, draft and help complete that finalization, with actual child attribution. The parent retains responsibility for the integrated result; the Host settles the whole execution family. No further ordinary research, independent assignments, succession, Admission, public disclosure or Executive Epoch checkpoint is authorized.",
            lifecycle="active", current_holder_participant_id=_text(value["participant_id"], "participant_id"),
            holder_generation=1, routine_succession=False, created_by=issuer, last_direction_by=issuer,
            reason="explicit end-stage assignment after canonical admitted result")
        writes.append(_write(state, document, new=True))
        writes.extend(_new_participant_and_launch(state, participant_id=value["participant_id"], launch_id=value["launch_id"],
            kind="assignment", target_id=identity, responsibility_id=responsibility_id, role="closeout", issuer=issuer, purpose="initial"))
        result = {"assignment_id": identity, "participant_id": value["participant_id"], "launch_id": value["launch_id"],
                  "admitted_result_digest": digest, "execution_state": "not_started"}
    elif operation == "reconcile_role1_mandate":
        identity = role1_responsibility_id(state.mission_id)
        record = state.read("responsibility", identity)
        _expected(record, value)
        document = deep_thaw(record["document"])
        if (document["role"] != "role1" or document["created_by"] != "host"
                or document["mandate"] not in GENERATED_ROLE1_MANDATES):
            _fail("mission_organization_conflict", "Only the exact former Host-generated Role1 mandate can be replaced.")
        document["mandate"] = ROLE1_MISSION_MANDATE
        writes.append(_write(state, document))
        result = {"responsibility_id": identity}
    elif operation in {"bootstrap", "establish_investigation", "provision_supervisor"}:
        bootstrap = operation == "bootstrap"
        if operation == "provision_supervisor":
            prefix = _TEAM_PREFIXES["responsibility_id"]
            suffix = _text(value["responsibility_id"], "responsibility_id").removeprefix(prefix)
            if (not re.fullmatch(r"[1-9][0-9]*", suffix)
                    or any(value[key] != start + suffix for key, start in _TEAM_PREFIXES.items())):
                _fail("mission_organization_invalid", "use the three matching positive-numbered Apeiros team identities")
            role1 = role1_responsibility_id(state.mission_id)
            _settled_office(state, role1)
            _active_executive(state, state.read("responsibility", role1)["document"], receiving=False)
            value = {**value, "investigation_id": value["responsibility_id"], "mandate": _TEAM_MANDATE,
                     "maintenance_scopes": [], "routine_succession": True, "initial_context": "inherited"}
        elif not bootstrap and facts["role"] != "role1":
            _fail("mission_organization_permission_denied", "establishing investigation requires Role1")
        identity = role1_responsibility_id(state.mission_id) if bootstrap else _text(value["investigation_id"], "investigation_id")
        if not bootstrap and identity == role1_responsibility_id(state.mission_id):
            _fail("mission_organization_invalid", "investigation cannot reuse Role1 identity")
        scopes = _scopes(value["maintenance_scopes"])
        document = _document(state, "responsibility", identity, role="role1" if bootstrap else "investigation",
                             parent_responsibility_id=None if bootstrap else role1_responsibility_id(state.mission_id),
                             mandate=_text(value.get("mandate", ROLE1_MISSION_MANDATE), "mandate"), lifecycle="active", current_holder_participant_id=_text(value["participant_id"], "participant_id"),
                             holder_generation=1, routine_succession=True if bootstrap else _boolean(value["routine_succession"], "routine_succession"),
                             maintenance_scopes=scopes, created_by=issuer, last_direction_by=issuer, reason="initial establishment")
        writes.append(_write(state, document, new=True))
        opening = _opening_choice(state, document, value)
        writes.extend(_new_participant_and_launch(state, participant_id=value["participant_id"], launch_id=value["launch_id"], kind="responsibility", target_id=identity,
                                                  responsibility_id=identity, role="role1" if bootstrap else "executive", issuer=issuer, purpose="initial", opening=opening))
        result = {**opening, "responsibility_id": identity, "participant_id": value["participant_id"], "launch_id": value["launch_id"], "execution_state": "not_started"}
    elif operation == "assign_work":
        if facts["role"] not in {"role1", "executive", "researcher"}:
            _fail("mission_organization_permission_denied", "this role has no delegation authority")
        responsibility = state.read("responsibility", value["responsibility_id"])["document"]
        if responsibility["lifecycle"] != "active":
            _fail("mission_organization_permission_denied", "assignment requires an active responsibility")
        role = _choice(value["role"], _ASSIGNMENT_ROLES, "role")
        if role == "closeout":
            _fail("mission_organization_permission_denied", "only the exact canonical end-stage owner establishes closeout")
        if role in _FORMAL_ROLES and facts["role"] != "role1":
            _fail("mission_organization_permission_denied", "formal assignment requires current Role1")
        if role in _FORMAL_ROLES and value.get("formal_scope") is None:
            from .formal_assignment import FormalAssignmentError
            raise FormalAssignmentError("participant_formal_scope_required", "Supply the exact formal_scope or use commission_a1_review.")
        parent = _optional_text(value["parent_assignment_id"], "parent_assignment_id")
        if parent is None:
            allowed = facts["role"] == "role1" or (facts["role"] == "executive" and facts["responsibility_id"] == value["responsibility_id"])
        else:
            parent_doc = state.read("assignment", parent)["document"]
            allowed = parent_doc["responsibility_id"] == value["responsibility_id"] and (facts["role"] == "role1" or _can_direct(state, facts, "assignment", parent) or facts["assignment_id"] == parent)
            allowed = allowed and _disposition(state, "assignment", parent) == "continue"
            if facts["assignment_id"] is not None and role != "helper":
                allowed = False
        if not allowed:
            _fail("mission_organization_permission_denied", "assignment lies outside the current delegation scope")
        document = _document(state, "assignment", _text(value["assignment_id"], "assignment_id"), responsibility_id=value["responsibility_id"], parent_assignment_id=parent,
                             role=role, formal_scope=value.get("formal_scope"), instructions=_text(value["instructions"], "instructions"), lifecycle="active", current_holder_participant_id=_text(value["participant_id"], "participant_id"),
                             holder_generation=1, routine_succession=_boolean(value["routine_succession"], "routine_succession"), created_by=issuer, last_direction_by=issuer, reason="initial assignment")
        writes.append(_write(state, document, new=True))
        opening = _opening_choice(state, document, value)
        writes.extend(_new_participant_and_launch(state, participant_id=value["participant_id"], launch_id=value["launch_id"], kind="assignment", target_id=value["assignment_id"],
                                                  responsibility_id=value["responsibility_id"], role=role, issuer=issuer, purpose="initial", opening=opening))
        result = {**opening, "assignment_id": value["assignment_id"], "participant_id": value["participant_id"], "launch_id": value["launch_id"], "execution_state": "not_started"}
    elif operation in {"transfer_supervision", "balance_supervision"}:
        if operation == "transfer_supervision" and (
                facts["role"] != "role1" or facts["responsibility_id"] != role1_responsibility_id(state.mission_id)):
            _fail("mission_organization_permission_denied", "only current Role1 can change supervision")
        return _transfer_supervision(state, issuer, parsed["operation_id"], value,
                                     automatic=operation == "balance_supervision")
    elif operation in {"revise_investigation", "revise_assignment", "set_work_state", "prepare_successor", "transfer_responsibility"}:
        kind = "responsibility" if operation == "revise_investigation" else "assignment" if operation == "revise_assignment" else value["target_kind"]
        identity = value["investigation_id"] if operation == "revise_investigation" else value["assignment_id"] if operation == "revise_assignment" else value["target_id"]
        record = _target(state, kind, identity)
        _expected(record, value)
        document = deep_thaw(record["document"])
        if kind == "assignment" and document["role"] == "closeout":
            _fail("mission_organization_permission_denied", "end-stage assignment cannot inherit ordinary direction or succession")
        if kind == "assignment" and document["role"] in _FORMAL_ROLES and facts["role"] != "role1":
            _fail("mission_organization_permission_denied", "formal assignment direction and succession require Role1")
        succession = operation in {"prepare_successor", "transfer_responsibility"}
        if not _can_direct(state, facts, kind, identity, self_succession=succession):
            _fail("mission_organization_permission_denied", "effect requires competent current direction or succession authority")
        if kind == "assignment" and facts["role"] != "role1":
            # A new holder displaces this researcher. Ending an ancestor also
            # retires its researchers, even while they are suspended. Check
            # both succession operations under the current authority.
            terminal = ("completed", "withdrawn")
            retirement = operation == "set_work_state" and (
                value["state"] in terminal or document["lifecycle"] in terminal)
            if (succession and document["role"] == "researcher") or (retirement and _governs_researcher(state, document)):
                raise ResearcherDirectionDenied("role1_required",
                      "Only current Role1 may end a researcher's assignment, reverse its retirement or prepare or "
                      "transfer its successor. Send Role1 the recommendation and grounds. Keep active work moving.")
            if (operation == "set_work_state" and facts["role"] != "executive"
                    and (value["state"] == "suspended" or (value["state"] == "active" and document["lifecycle"] == "suspended"))
                    and _governs_researcher(state, document)):
                raise ResearcherDirectionDenied("supervisor_required",
                      "Only Role1 or the responsible executive may suspend or resume a researcher, including through an ancestor assignment.")
        if operation.startswith("revise_"):
            field = "mandate" if kind == "responsibility" else "instructions"
            document[field] = _text(value[field], field)
            if kind == "assignment" and "formal_scope" in value:
                document["formal_scope"] = value["formal_scope"]
            document["reason"] = _text(value["reason"], "reason")
            document["last_direction_by"] = issuer
            writes.append(_write(state, document))
            result = {"target_kind": kind, "target_id": identity, "direction_effective": True, "delivery": "not_established"}
            if kind == "assignment" and document["formal_scope"] is not None:
                participant = state.read("participant", document["current_holder_participant_id"])["document"]
                launch = state.read("launch", participant["launch_id"])["document"]
                ended = (participant["execution_state"] in {"stopped", "failed"} or
                         launch["state"] in {"failed", "cancelled"} or participant["status"] == "retired")
                result.update(formal_scope=document["formal_scope"], holder_execution_state=participant["execution_state"],
                              launch_state=launch["state"], holder_ended=ended,
                              grant_guidance="Changing an assignment does not restart its holder or renew a retained personal grant. "
                                             "For ended work or a prior grant, select a fresh eligible reviewer. Preserve holds.")
        elif operation == "set_work_state":
            allowed = {"active", "suspended", "closed"} if kind == "responsibility" else {"active", "suspended", "withdrawn", "completed"}
            document["lifecycle"] = _choice(value["state"], allowed, "state")
            document["reason"] = _text(value["reason"], "reason")
            document["last_direction_by"] = issuer
            writes.append(_write(state, document))
            result = {"target_kind": kind, "target_id": identity, "state": value["state"], "execution_reconciliation_required": True, "execution_effect": "not_established"}
        elif operation == "prepare_successor":
            responsibility_id = identity if kind == "responsibility" else document["responsibility_id"]
            role = ("role1" if document["role"] == "role1" else "executive") if kind == "responsibility" else document["role"]
            writes.extend(_new_participant_and_launch(state, participant_id=value["participant_id"], launch_id=value["launch_id"], kind=kind, target_id=identity,
                                                      responsibility_id=responsibility_id, role=role, issuer=issuer, purpose="succession",
                                                      opening_note=_text(value["opening_note"], "opening_note") if "opening_note" in value else None))
            result = {"target_kind": kind, "target_id": identity, "participant_id": value["participant_id"], "launch_id": value["launch_id"], "holder_changed": False}
        else:
            if document["current_holder_participant_id"] != value["expected_holder_participant_id"]:
                _fail("mission_organization_conflict", "current holder differs from transfer expectation")
            successor = state.read("participant", value["successor_participant_id"])["document"]
            launch = state.read("launch", successor["launch_id"])["document"]
            if successor["status"] != "preparing" or successor["execution_id"] is None or launch["purpose"] != "succession" or launch["target_kind"] != kind or launch["target_id"] != identity:
                _fail("mission_organization_permission_denied", "successor is not a bound preparatory participant for this responsibility")
            predecessor = deep_thaw(state.read("participant", document["current_holder_participant_id"])["document"])
            predecessor["status"] = "retired"
            successor = deep_thaw(successor)
            successor["status"] = "active"
            document["current_holder_participant_id"] = successor["record_id"]
            document["holder_generation"] += 1
            writes.extend((_write(state, document), _write(state, predecessor), _write(state, successor)))
            result = {"target_kind": kind, "target_id": identity, "previous_holder_participant_id": predecessor["record_id"], "current_holder_participant_id": successor["record_id"], "holder_generation": document["holder_generation"], "assignments_reissued": False}
    elif operation == "authorize_dispatch":
        record = state.read("launch", value["launch_id"])
        _expected(record, value)
        launch = deep_thaw(record["document"])
        if launch["state"] not in {"authorized", "failed"}:
            _fail("mission_launch_already_dispatched", "reconcile the original dispatch instead of starting another participant")
        dispatch_id = _text(value["dispatch_id"], "dispatch_id")
        if launch["state"] == "failed":
            # Only report_launch_failure can establish this state, after the
            # Host has positively reconciled original noncreation. A changed
            # work revision needs a new explicit launch decision, not retry.
            current = _target(state, launch["target_kind"], launch["target_id"])
            if current["revision"] != launch["dispatch_target_revision"]:
                _fail("mission_launch_reauthorization_required", "failed launch target changed; authorize the new work explicitly")
            if dispatch_id == launch["dispatch_id"]:
                _fail("mission_launch_binding_mismatch", "a new attempt requires a fresh dispatch identity")
        disposition = _disposition(state, launch["target_kind"], launch["target_id"])
        if disposition != "continue":
            result = _launch_result(state, launch, disposition="withheld")
            result["work_disposition"] = disposition
        else:
            launch["state"] = "dispatched"
            launch["dispatch_id"] = dispatch_id
            launch["dispatch_target_revision"] = _target(state, launch["target_kind"], launch["target_id"])["revision"]
            launch["failure"] = None
            writes.append(_write(state, launch))
            result = _launch_result(state, launch, disposition="dispatch")
    elif operation == "bind_materialization":
        launch = deep_thaw(state.read("launch", value["launch_id"])["document"])
        if launch["state"] not in {"dispatched", "materialized"} or launch["dispatch_id"] != value["dispatch_id"]:
            _fail("mission_launch_binding_mismatch", "materialization lacks its original authorized dispatch")
        for key in ("execution_id", "native_thread_id"):
            _text(value[key], key)
            if launch[key] is not None and launch[key] != value[key]:
                _fail("mission_launch_binding_mismatch", "logical launch already materialized a different execution")
        participant = deep_thaw(state.read("participant", launch["participant_id"])["document"])
        if launch["state"] != "materialized":
            lookup = getattr(state.records, "native_binding_participant_ids", None)
            if lookup is not None:
                identities = lookup(execution_id=value["execution_id"], native_thread_id=value["native_thread_id"])
            elif isinstance(state.records, dict):
                identities = (identity for kind, identity in state.records if kind == "participant")
            else:
                _fail("mission_organization_integrity", "persistent launch binding requires an indexed native identity lookup")
            for identity in identities:
                if identity != participant["record_id"]:
                    existing = state.read("participant", identity)["document"]
                    if existing["execution_id"] == value["execution_id"] or existing["native_thread_id"] == value["native_thread_id"]:
                        _fail("mission_launch_binding_mismatch", "native execution is already bound to a different participant")
            launch.update(state="materialized", execution_id=value["execution_id"], native_thread_id=value["native_thread_id"])
            appointed = _target(state, launch["target_kind"], launch["target_id"])["document"]["current_holder_participant_id"] == participant["record_id"]
            status = "retired" if participant["status"] == "retired" else "preparing" if launch["purpose"] == "succession" else "active" if appointed else "retired"
            participant.update(status=status, execution_id=value["execution_id"], native_thread_id=value["native_thread_id"], execution_state="not_started")
            writes.extend((_write(state, launch), _write(state, participant)))
        disposition = _disposition(state, launch["target_kind"], launch["target_id"])
        if participant["status"] == "retired":
            disposition = "stop"
        elif disposition == "continue" and participant["status"] == "preparing":
            disposition = "prepare"
        result = {**_launch_result(state, launch, disposition=disposition), "execution_id": value["execution_id"], "native_thread_id": value["native_thread_id"]}
    elif operation == "report_launch_failure":
        record = state.read("launch", value["launch_id"])
        _expected(record, value)
        launch = deep_thaw(record["document"])
        if not _boolean(value["noncreation_established"], "noncreation_established") or launch["state"] not in {"authorized", "dispatched"}:
            _fail("mission_launch_outcome_unresolved", "unknown creation cannot be reported as failed noncreation")
        launch.update(state="failed", failure=_text(value["failure"], "failure"))
        if launch["dispatch_target_revision"] is None:
            launch["dispatch_target_revision"] = _target(state, launch["target_kind"], launch["target_id"])["revision"]
        writes.append(_write(state, launch))
        result = {"launch_id": launch["record_id"], "state": "failed", "noncreation_established": True}
    elif operation == "report_execution":
        _text(value["execution_id"], "execution_id")
        _text(value["native_thread_id"], "native_thread_id")
        participant = deep_thaw(state.read("participant", value["participant_id"])["document"])
        if participant["execution_id"] != value["execution_id"] or participant["native_thread_id"] != value["native_thread_id"]:
            _fail("mission_participant_binding_mismatch", "execution report names a different participant incarnation")
        participant["execution_state"] = _choice(value["execution_state"], {"running", "suspended", "stopped", "failed"}, "execution_state")
        writes.append(_write(state, participant))
        result = {"participant_id": participant["record_id"], "execution_state": participant["execution_state"], "responsibility_changed": False}
    elif operation == "grant_maintenance":
        scope = _scope(value["scope"])
        if facts["role"] != "role1" and not _maintenance_scope(state, facts, scope):
            _fail("mission_organization_permission_denied", "cannot delegate maintenance beyond actual authority")
        grantee_kind = _choice(value["grantee_kind"], {"participant", "responsibility", "assignment"}, "grantee_kind")
        authorize_inspection(state, binding, grantee_kind, value["grantee_id"])
        grant = _document(state, "maintenance_grant", _text(value["grant_id"], "grant_id"), grantee_kind=grantee_kind, grantee_id=value["grantee_id"], scope=scope,
                          lifecycle="active", issuer_participant_id=issuer, issuer_responsibility_id=facts["responsibility_id"], reason=_text(value["reason"], "reason"))
        writes.append(_write(state, grant, new=True))
        result = {"grant_id": grant["record_id"], "lifecycle": "active"}
    elif operation == "revoke_maintenance":
        record = state.read("maintenance_grant", value["grant_id"])
        _expected(record, value)
        grant = deep_thaw(record["document"])
        if facts["role"] != "role1" and (facts["assignment_id"] is not None or facts["responsibility_id"] != grant["issuer_responsibility_id"]):
            _fail("mission_organization_permission_denied", "grant revocation requires continuing issuer responsibility")
        grant.update(lifecycle="revoked", reason=_text(value["reason"], "reason"))
        writes.append(_write(state, grant))
        result = {"grant_id": grant["record_id"], "lifecycle": "revoked"}
    return OrganizationChange(tuple(writes), result)


def organization_operation_inputs(*, participant: bool = False) -> Mapping[str, tuple[str, ...]]:
    """Discover the exact keys; concrete value schemas remain this closed owner."""
    return deep_freeze({operation: tuple(sorted(keys)) for operation, keys in _INPUT_KEYS.items()
                        if not participant or operation not in _HOST_OPERATIONS})


def organization_usage(*, participant: bool, for_operation: str | None = None) -> dict[str, Any]:
    from .comparison_evidence import SOURCE_COMPARISON_FIELDS

    operations = organization_operation_inputs(participant=participant)
    terms = {
        "binding": "authenticated by Host; never supplied by the model",
        "authority": "current affected responsibility is checked at commit; original operation recovery does not reissue an effect",
    }
    if participant and for_operation in {None, "list"}:
        terms["a1_reviews"] = {
            "call": {"operation": "list", "input": {"kind": "a1_reviews"}},
            "scope": "Role1 sees pending triage by Candidate with shared support, changed fields, assignments and blockers. "
                     "An A1 reviewer sees only its Candidate family without staffing. Pass next_after as after.",
            "commission": "Only Role1 can select exact revision numbers of a single Candidate with commission_a1_review.",
        }
        terms["research_coverage"] = {
            "call": {"operation": "list", "input": {"kind": "research_coverage"}},
            "supervision": {
                "call": {"operation": "list", "input": {"kind": "research_coverage",
                                                          "focus": {"view": "supervision"}}},
                "scope": "Active researcher assignments under your responsibility, including blocked and "
                         "non-running holders. Suspended or ended work, helpers and formal roles are excluded. "
                         "Role1 may set focus.responsibility_id to any active investigation. "
                         "Keep the same focus when passing next_after as after.",
                "counts": "For Role1, supervision_responsibilities includes each active responsibility, its "
                          "current holder and its full active_researchers count, including zero.",
                "direction": "To change a researcher's brief within your remit, use revise_assignment. "
                             "Copy id, revision and payload_digest from the same current assignment row. "
                             "Inspect the full instructions before replacing them.",
                "direction_usage": {"operation": "usage", "input": {"for_operation": "revise_assignment"}},
            },
            "scope": "Role1 sees the Mission. An investigation executive sees its responsibility. "
                     "Includes investigation leads, researchers and assigned helpers. "
                     "Review, advisory and closeout remain in ordinary organization reads.",
            "resumption": "List without focus to inspect temporary suspensions. Check the full reason and "
                          "any ancestor holds. When the condition clears, the responsible executive or Role1 "
                          "can use set_work_state with the assignment's current revision and digest.",
            "order": "Blocked or non-running open work, then running work, then ended work. "
                     "Newest recorded work, blocking record or holder change first in each group. "
                     "Pass next_after unchanged as after. Each page reads current state. "
                     "Changes can move records between pages. page_size defaults to 12 and accepts 1 to 200.",
            "meaning": "Running requires continuing work and a running current holder. "
                       "Inspect the actual purpose for manuscript versus proof work. "
                       "Neither assignment counts nor execution state establish mathematical progress.",
            "details": "Read the full mandate, instructions and reason with operation=read and the row's kind, id and revision. "
                       "For the work itself use rh_mission_inspect operation=organization with target {kind,id}.",
        }
        terms["research_decisions"] = {
            "call": {"operation": "list", "input": {"kind": "research_decisions"}},
            "scope": "Current researchers and executives can use focus.view affected and connections. "
                     "The other views and the unfocused inventory are for executives. Compare the selected "
                     "questions and Context accounts, including accounts without an explicit connection.",
            "focus": {
                "affected": "Set since to the last examined commit. See changes linked to your work or "
                            "work you supervise. Follow next_after even through empty pages. At the end "
                            "use complete_through as the next since. Revisit earlier work after a transfer.",
                "affected_example": {"operation": "list", "input": {"kind": "research_decisions",
                                     "focus": {"view": "affected", "since": 120}}},
                "connections": "Supply one exact scientific source id@revision. Incoming shows recorded links to it. "
                               "Set direction to outgoing for links from it. Inspect the actual use, objections "
                               "and corrections. A link alone establishes neither reliance nor independent review.",
                "connections_example": {"operation": "list", "input": {"kind": "research_decisions",
                                        "focus": {"view": "connections", "source": "candidate:example@1",
                                                  "direction": "incoming"}}},
                "example": {"operation": "list", "input": {"kind": "research_decisions",
                             "focus": {"view": "accounts", "question": "uniformity"}}},
                "selection": "Without focus, page the complete inventory. Use focus.view questions, accounts, "
                             "alternatives, uses or all. Filter full text by question (literal), source (exact id@revision), "
                             "treatment_id, or kind and zero-based index. uses accepts role history, recognition or reliance. "
                             "Keep focus unchanged with after. Read the selected argument and its limits.",
                "consequences": "Use view consequences with optional source (exact id@revision). See authored "
                             "Context roles, changes and explicit Strategy inputs together. Inspect incoming for other "
                             "uses and check any decisions excluding further work. View shared_reliance selects "
                             "sources with explicit reliance in multiple exposed treatments, even before a change. "
                             "Compare the passages to see which deductions, if any, need the same assumption.",
                "comparisons": "Use view comparisons across investigations or source for one exact Evidence "
                             "id@revision. Optional since is an exclusive commit. Use aspect to find rows supplying "
                             "one named field and search only it with optional question (case-insensitive literal). "
                             "Without aspect, question searches all fields. Follow next_after even on empty pages. "
                             "Use more_comparisons for additional rows of one record. Inspect compare for the "
                             "selected step, read for all fields, and consequences for uses and decisions.",
                "comparison_fields": list(SOURCE_COMPARISON_FIELDS),
                "comparison_example": {"operation": "list", "input": {"kind": "research_decisions",
                                       "focus": {"view": "comparisons", "aspect": "missing_implication"}}},
                "changes": "Use focus {view:changes, since:project_commit} for subsequent scientific revisions. "
                           "Use view repairs with the same since for authored Candidate repairs. Follow next_after "
                           "even through empty pages. inspect_uses follows a repaired revision to recorded users. "
                           "check_holder looks up current responsibility including succession. Review dependency "
                           "and exact scope before notifying anyone. Contributions also finds unintegrated work.",
                "coverage": "Use view coverage with optional question, contributor (including prior holders), "
                            "or group running, not_running, blocked or ended. Scope follows research_coverage.",
                "reviews": "Use view reviews for intermediate cases, optionally source (exact Candidate, Case or "
                           "publication) or since (case opening commit, exclusive). Complete targets use a1_reviews.",
            },
            "meaning": "Shared sources alone establish no agreement or dependence. Inspect the accounts before "
                       "allocating work. This read neither scores nor reassigns anyone. Use page_size and pass next_after as after.",
        }
    if participant and for_operation in {None, "preview_opening", "assign_work", "establish_investigation"}:
        terms["preview_opening"] = {
            "call": {"operation": "preview_opening", "input": {"operation": "assign_work", "input": {}}},
            "guidance": "Choose assign_work for a new top-level researcher or establish_investigation for a new lead. "
                        "Fill the inner input with that operation's complete proposed inputs, omitting opening_preview_sha256. "
                        "Check the question, names and material offered. This read-only preview reserves nothing, "
                        "launches nobody and guarantees no eligibility or authorization. Submit creation separately.",
        }
    if for_operation is None:
        return {"operations": deep_thaw(operations), **terms}
    read_inputs = {
        "usage": ([], ["for_operation"]),
        "read": (["id", "kind"], ["revision"]),
        "list": ([], ["after", "kind", "page_size"] + (["focus"] if participant else [])),
    }
    if participant:
        read_inputs["preview_opening"] = (["operation", "input"], [])
    if for_operation in read_inputs:
        required, optional = read_inputs[for_operation]
    elif for_operation in operations:
        required = list(operations[for_operation])
        optional = sorted(_OPTIONAL_INPUT_KEYS.get(for_operation, ()))
    else:
        return {
            "status": "error",
            "error": {"code": "mission_usage_target_unavailable",
                      "message": "No organization guide for this operation on this interface."},
            "correction": {"operation": "usage", "input": {}},
        }
    guide = {"operation": for_operation, "required_inputs": required, "optional_inputs": optional, **terms}
    if for_operation == "transfer_supervision":
        guide["supervision"] = (
            "Current Role1 only. Select an active top-level researcher assignment and a different active "
            "responsibility with a running executive. List research_coverage with focus.view supervision "
            "for current assignments and supervision_responsibilities. Inspect the obligations before moving. Copy "
            "each revision and payload_digest into the matching expected fields. Explain obligations, shared_work "
            "(including who still needs any calculations), and reason. The whole ordinary assignment family moves "
            "together. First resolve pending launches or succession. Formal work stays separate. The assignment "
            "retains the handoff and the prior revision for inspection. Holders, threads, grants and lifecycle "
            "do not change. Responsibility-scoped permissions follow current membership. Verify delivery of "
            "obligations separately. Recover an uncertain operation by original_operation before acting again."
        )
        guide["additional_assignments"] = {
            "type": "nonempty array when supplied", "required_item_fields": sorted(_SUPERVISION_ASSIGNMENT_INPUTS),
            "guidance": "For one joint move, list the other distinct top-level researcher assignments here. "
                        "Each item has exactly the six fields above with its own revision, digest and handoff. "
                        "All use the same source and destination. All families move together or none do. "
                        "The first result keeps its own fields. additional_transfers gives the other results in input order.",
        }
    if for_operation in {"assign_work", "prepare_successor", "transfer_responsibility", "transfer_supervision", "set_work_state"}:
        guide["researcher_authority"] = (
            "Only current Role1 may complete or withdraw a researcher's assignment or reverse that decision, "
            "including through an ancestor assignment. Only current Role1 may prepare or transfer its successor. "
            "The responsible executive can redirect work directly. "
            "Send a proposed retirement or replacement and its grounds to Role1 for judgment. Continue useful "
            "work during consideration. Only Role1 or the responsible executive may temporarily suspend or "
            "resume a researcher, including through an ancestor assignment. Give the reason and resumption "
            "condition for a genuine suspension. A stopped holder does not end the assignment. For replacement, "
            "Role1 prepares a successor, verifies its bound preparation and transfers the same assignment."
        )
    if "routine_succession" in required:
        guide["routine_succession"] = {
            "type": "boolean",
            "guidance": "Use JSON true to let an eligible holder direct its own routine succession, or false "
                        "to leave that decision to a directing participant. With either value, researcher and formal "
                        "succession require current Role1. Neither choice launches a successor.",
        }
    if for_operation in {"assign_work", "establish_investigation"}:
        guide["initial_context"] = {
            "choices": sorted(_INITIAL_CONTEXTS), "default": "inherited",
            "guidance": "Opening options apply only when creating a new investigation or a researcher with parent_assignment_id=null. "
                        "Omit for other roles. Choose formulate_first for a fresh view without inherited maintenance "
                        "(maintenance_scopes=[] for a new lead). Give a neutral name, question and necessary constraints. "
                        "Keep corrections and obligations explicit. Use ordinary inheritance for continuity, repair or review. "
                        "The launch choice never limits shared reads, resets exposure or certifies independence.",
        }
        guide["opening_preview_sha256"] = (
            "Optionally copy preview.opening_preview_sha256 from preview_opening into the creation input to "
            "compare the opening at delivery. This lowercase SHA256 grants no authority."
        )
    if for_operation == "establish_investigation":
        guide["mandate"] = (
            "Role1 can commission distinct investigations of the same question. Each lead may choose a framing, "
            "staff its own inquiry, develop theory and explain a disagreement with exact support. Share findings "
            "across investigations. Role1 retains integrated Strategy and formal commissioning."
        )
    if for_operation == "commission_a1_review":
        guide["selection"] = (
            "Role1 only. Copy the bare candidate_id and an explicit nonempty list of distinct revision numbers from "
            "list kind=a1_reviews. All selected revisions must still await triage without an active or suspended "
            "reviewer. Core derives each digest, the Mission's current scientific Context and separate assignments "
            "atomically. Inspect stopped work before replacement. Each reviewer needs a personal grant and a separate "
            "recorded disposition. Recover an uncertain request by original_operation before commissioning again."
        )
    if participant and for_operation == "revise_assignment":
        guide["ordinary_researcher"] = {
            "guidance": "The current executive can change the brief of an active researcher in the same "
                        "assignment, including after a change of supervisor. For a decision within the existing "
                        "brief, send the holder actionable input using rh_mission_message instead. "
                        "Check the full brief, holder, outstanding obligations and calculations. "
                        "Set assignment_id from the coverage id or the full read's record_id. From that same row "
                        "copy revision to expected_revision and payload_digest to expected_payload_digest. "
                        "Supply the full new instructions and reason. Omit formal_scope. A revision neither "
                        "starts a stopped holder nor confirms delivery. Inspect the actual response. "
                        "On a stale refusal read the current assignment and reconsider. For an uncertain "
                        "outcome recover the original_operation before acting again.",
            "read": {"operation": "read", "input": {"kind": "assignment", "id": "assignment.example"}},
            "example": {"operation": "revise_assignment", "input": {
                "assignment_id": "assignment.example", "expected_revision": 2,
                "expected_payload_digest": "<copy payload_digest from that revision>",
                "instructions": "Develop the new construction and check where it applies. Preserve the prior "
                                "bound and finish the shared calculation for its other users.",
                "reason": "The earlier question is settled and the construction opens another route.",
            }},
        }
    if for_operation in ("assign_work", "revise_assignment"):
        guide["formal_scope"] = (
            "On every formal direction supply role, target {kind,identity,revision,payload_sha256} and context "
            "{id,revision,payload_sha256}. Use the bare Candidate ID or full Evidence ID. The Context ID is "
            "context:<entire stored name>. A stored name beginning with context. retains that prefix. "
            "Ensure instructions name only the exact assigned target. Use commission_a1_review for independent A1 triage."
        )
    if for_operation == "assign_work":
        guide["assignment_roles"] = {
            "ordinary": sorted(_ASSIGNMENT_ROLES - _FORMAL_ROLES - {"closeout"}),
            "formal": sorted(_FORMAL_ROLES),
            "guidance": "Use researcher for branch research, helper for delegated support, or advisory for a bounded single turn. "
                        "Researchers may pursue a connection across investigations or a construction whose application is still unknown. "
                        "For a historical Scout or Historian, put the exact advisory Context and question in instructions. "
                        "Ordinary roles omit formal_scope. Current Role1 must supply the matching formal_scope for formal roles. "
                        "A top-level assignment uses parent_assignment_id=null. A child uses its actual parent assignment ID.",
        }
    elif for_operation == "prepare_successor":
        guide["opening_note"] = (
            "Optional nonempty text for this successor’s opening turn. Use it for an initial handoff or question. "
            "The target responsibility or assignment retains its existing mandate or instructions."
        )
    elif for_operation == "grant_maintenance":
        guide["candidate_scope_example"] = {
            "owner_kind": "candidate", "owner_id": "squarefree-product-cases", "treatment_ids": None,
        }
        guide["evidence_scope_example"] = {
            "owner_kind": "evidence", "owner_id": "local-rank-calculation", "treatment_ids": None,
        }
        guide["candidate_guidance"] = (
            "Use the Candidate's bare identity as owner_id. Select the actual participant, assignment or "
            "responsibility in grantee_kind and grantee_id. Role1 can issue this grant. Other issuers "
            "must already hold the scope. An organic native helper can ask its parent to arrange the grant."
        )
        guide["evidence_guidance"] = (
            "Use the Evidence's bare identity as owner_id. An organic native helper shares its parent's "
            "participant binding. The parent can arrange a grant to that participant for the exact Evidence."
        )
    return guide


def organization_operation_optional_inputs() -> Mapping[str, tuple[str, ...]]:
    """Closed optional fields; omission does not add authority or change scope."""
    return deep_freeze({operation: tuple(sorted(_OPTIONAL_INPUT_KEYS.get(operation, ()))) for operation in _INPUT_KEYS})
