"""Participant-facing composition of the shared Mission scientific owners.

The Host supplies the actual execution binding.  Model requests supply meaning,
never their own identity or role.  Current effect authority is checked again by
the Store inside the committing transaction.
"""
from __future__ import annotations

import hashlib
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .json_support import canonical_json_bytes
from .operation_timing import operation_timing_stage
from .participant_authority import (
    ParticipantAuthority, authority_actor, issue_participant_authority,
    validated_participant_binding,
)
from .research_model import deep_thaw


_EXACT_SCIENTIFIC_READ_EXAMPLE = """// Set recordId to the returned Evidence or Candidate handle, including @revision for a pinned read.
const reply = JSON.parse(await tools.rh_mission_research_read({mode: "retrieve",
  selection: {mode: "read", ids: [recordId], purpose: "Read the selected result and its qualifications"}}));
const item = reply.result?.items?.[0];
if (item?.status !== "readable") {
  text(item ?? reply);
} else {
  const body = JSON.parse(item.readable_content);
  store("scientificRecord:" + item.id, item);
  const fields = item.kind === "evidence"
    ? ["exact_scope", "limitations", "non_inferences", "source_navigation"]
    : ["exact_statement", "standing", "hypotheses", "limitations", "non_inferences", "supporting_refs"];
  text({id: item.id, kind: item.kind, available_fields: Object.keys(body),
    newer_revision: item.newer_revision, linked_repair_candidates: item.linked_repair_candidates,
    linked_complete_target_successors: item.linked_complete_target_successors, canonical_item: body.canonical_item,
    selected: Object.fromEntries(fields.filter(k => Object.hasOwn(body, k)).map(k => [k, body[k]])),
    missing_fields: fields.filter(k => !Object.hasOwn(body, k))});
}"""


def _has_retained_direction(row: Mapping[str, Any]) -> bool:
    doc = row["document"]
    return (row["record_kind"] == "launch" and "opening_note" in doc
            or row["record_kind"] == "participant" and doc.get("status") in {"retired", "preparing", "pending"}
            or row["record_kind"] in {"assignment", "responsibility"} and doc.get("lifecycle") in {
                "closed", "withdrawn", "completed", "suspended"})


def _direction_context(row: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any] | None:
    """Annotate an authorized read without reinterpreting the original document."""
    kind, identity = row["record_kind"], row["record_id"]
    doc = row["document"]
    historical = row["revision"] != current["revision"]
    if not historical and not _has_retained_direction(row):
        return None
    if kind == "launch":
        # Even the newest launch row preserves its one-time opening.
        kind, identity = doc["target_kind"], doc["target_id"]
        meaning = "Launch notes describe a one-time opening. Read the target for current direction."
    elif historical:
        meaning = ("This revision is superseded. Its directions, holder and status describe that time. "
                   "Read the current record before acting. Preserve surviving obligations and effective holds.")
    elif kind == "participant":
        meaning = "This participant has no current directing authority. Check the appointment before routing work."
        kind = "assignment" if doc["assignment_id"] else "responsibility"
        identity = doc["assignment_id"] or doc["responsibility_id"]
    else:
        return {"meaning": "This work is suspended or ended. Its recorded purpose does not authorize execution."}
    return {"superseded": historical, "head_revision": current["revision"], "meaning": meaning,
            "read_current": {"operation": "read", "input": {"kind": kind, "id": identity}}}


@dataclass(frozen=True, slots=True)
class _Work:
    document: dict[str, Any]
    revision: int
    created_at: str
    changed_at: str
    holder_state: str | None
    holder_status: str | None
    payload_digest: str


def _work_in_snapshot(service, authority: ParticipantAuthority) -> dict[tuple[str, str], _Work]:
    """Read once for both views. Leave large instructions, grants and prior holders in the Store."""
    scope = None if authority.role == "role1" else authority.responsibility_id
    with service._store.snapshot_connection() as connection:
        rows = connection.execute("""
            SELECT h.record_kind, h.record_id, h.revision, r.created_at, first.created_at,
                   json_extract(r.document_json, '$.role'),
                   json_extract(r.document_json, '$.lifecycle'),
                   json_extract(r.document_json, '$.parent_assignment_id'),
                   json_extract(r.document_json, '$.responsibility_id'),
                   json_extract(r.document_json, '$.current_holder_participant_id'),
                   p.created_at, json_extract(p.document_json, '$.execution_state'),
                   json_extract(p.document_json, '$.status'), h.payload_digest
              FROM mission_organization_head h
              JOIN mission_organization_revision r
                ON (r.mission_id, r.record_kind, r.record_id, r.revision) =
                   (h.mission_id, h.record_kind, h.record_id, h.revision)
              LEFT JOIN mission_organization_revision first
                ON (first.mission_id, first.record_kind, first.record_id, first.revision) =
                   (h.mission_id, 'assignment', h.record_id, 1) AND h.record_kind = 'assignment'
              LEFT JOIN mission_organization_head holder
                ON (holder.mission_id, holder.record_kind, holder.record_id) =
                   (h.mission_id, 'participant', json_extract(r.document_json, '$.current_holder_participant_id'))
              LEFT JOIN mission_organization_revision p
                ON (p.mission_id, p.record_kind, p.record_id, p.revision) =
                   (holder.mission_id, holder.record_kind, holder.record_id, holder.revision)
             WHERE h.mission_id = ? AND h.record_kind IN ('responsibility', 'assignment')
               AND (? IS NULL OR CASE WHEN h.record_kind = 'assignment'
                       THEN json_extract(r.document_json, '$.responsibility_id') ELSE h.record_id END = ?)
        """, (service._mission_id, scope, scope)).fetchall()
    return {
        (kind, identity): _Work(
            {"record_kind": kind, "record_id": identity, "role": role, "lifecycle": lifecycle,
             "parent_assignment_id": parent, "responsibility_id": rid or identity,
             "current_holder_participant_id": holder},
            revision, created or updated, max(updated, reported or updated), execution, status, digest,
        )
        for kind, identity, revision, updated, created, role, lifecycle, parent, rid, holder,
            reported, execution, status, digest in rows
    }


class _ResearchCoverage:
    """Organization facts for the current cut. Scientific assessment stays with the investigators."""

    def __init__(self, service, authority, work):
        from .mission_organization import _assignment_ancestry, _work_disposition

        self.scope = "mission" if authority.role == "role1" else "responsibility"
        self.state = service._organization_state()
        self.binding = authority.binding
        self.work = work
        self.counts = {role: dict(running=0, not_running=0, blocked=0, ended=0)
                       for role in ("researcher", "investigation", "helper")}
        self.running = Counter()
        self.rows = []
        self.resumable = set()
        for (kind, identity), item in work.items():
            doc = item.document
            role = doc["role"]
            if role not in self.counts:
                continue
            chain = [doc]
            if kind == "assignment":
                chain = [record["document"] for record in _assignment_ancestry(
                    identity, lambda key: {"document": work["assignment", key].document})]
                chain.append(work["responsibility", doc["responsibility_id"]].document)
            disposition, cause = _work_disposition(chain)
            # The nearest hold can mask another suspension higher in the chain.
            # Only expose a local resume selector when this is the sole hold.
            if (role == "researcher" and disposition == "suspend" and cause is doc
                    and all(ancestor["lifecycle"] == "active" for ancestor in chain[1:])):
                self.resumable.add(identity)
            blocked_by = None
            changed = item.changed_at
            if cause is not None and cause is not doc:
                owner = (cause["record_kind"], cause["record_id"])
                blocked_by = {"kind": owner[0], "id": owner[1], "revision": work[owner].revision,
                              "lifecycle": cause["lifecycle"]}
                changed = max(changed, work[owner].changed_at)
            if doc["lifecycle"] in {"completed", "withdrawn", "closed"}:
                group = "ended"
            elif disposition != "continue":
                group = "blocked"
            elif item.holder_state == "running" and item.holder_status == "active":
                group = "running"
                if role == "researcher":
                    self.running[doc["responsibility_id"]] += 1
            else:
                group = "not_running"
            self.counts[role][group] += 1
            self.rows.append({
                "kind": kind, "id": identity, "revision": item.revision, "role": role,
                "responsibility_id": doc["responsibility_id"], "lifecycle": doc["lifecycle"],
                "holder_participant_id": doc["current_holder_participant_id"],
                "holder_execution_state": item.holder_state, "group": group, "changed_at": changed,
                "work_disposition": disposition, "blocked_by": blocked_by,
            })
        self.rows.sort(key=self._position, reverse=True)
        # Supervision follows the effective work, even if the holder is waiting or not running.
        self.supervision = {}
        for row in self.rows:
            if (row["role"] == "researcher" and row["lifecycle"] == "active"
                    and row["work_disposition"] == "continue"):
                self.supervision.setdefault(row["responsibility_id"], []).append(row)

    @staticmethod
    def _position(row):
        # Keyset continuation, independent of the last row's current position.
        tier = {"ended": 0, "running": 1, "blocked": 2, "not_running": 2}[row["group"]]
        return [f"{tier}/{row['changed_at']}", f"{row['kind']}:{row['id']}"]

    def supervision_page(self, authority, focus, after, page_size):
        from .mission_interface import MissionInterfaceError
        from .research_decisions import _keyset

        if focus.get("view") != "supervision" or set(focus) - {"view", "responsibility_id"}:
            raise ValueError("Use research_coverage focus.view supervision with an optional responsibility_id.")
        office = focus.get("responsibility_id", authority.responsibility_id)
        if not isinstance(office, str) or not office or office.strip() != office or "\x00" in office:
            raise ValueError("focus.responsibility_id must be an exact responsibility id.")
        facts = authority.material["authorization"]
        target = self.work.get(("responsibility", office))
        authorized = office == authority.responsibility_id
        if not authorized and authority.role == "role1" and target is not None:
            office_doc = self.state.read("responsibility", office)["document"]
            authorized = (office_doc["role"] == "investigation"
                          and office_doc["parent_responsibility_id"] == authority.responsibility_id)
        if (not facts["current_holder"] or facts["preparing"] or facts["work_disposition"] != "continue"
                or not authorized or target is None or target.document["lifecycle"] != "active"):
            raise MissionInterfaceError(
                "mission_organization_permission_denied",
                "Supervision requires your own active responsibility or an active investigation of current Role1.",
            )

        resolved = {"view": "supervision", "responsibility_id": office}
        rows = self.supervision.get(office, ())
        page = _keyset({"mission_id": authority.mission_id, "focus": resolved}, after,
                       [authority.participant_id, resolved],
                       lambda pos: self.page(pos, page_size, selected=rows), kind="research_coverage")
        page["scope"] = "responsibility"
        return page

    def _details(self, row, *, complete=False):
        from .mission_organization import authorize_inspection

        kind, identity = row["kind"], row["id"]
        authorize_inspection(self.state, self.binding, kind, identity)
        target = self.state.read(kind, identity)["document"]
        purpose = target["mandate"] if kind == "responsibility" else target["instructions"]

        def excerpt(value, length):
            return value if len(value) <= length else value[:length - 1] + "…"

        result = {**row, "purpose": purpose if complete else excerpt(purpose, 200),
                  "reason": target["reason"] if complete else excerpt(target["reason"], 144)}
        if kind == "responsibility":
            result["running_researchers"] = self.running[identity]
        return result

    @staticmethod
    def _limits():
        return {
            "proof_development": "unknown", "scientific_progress": "unknown", "bet_staffing": "unknown",
            "interpretation": "Running is recorded execution. Check actual activity separately. Researcher roles include manuscript work. "
                              "Use work_disposition for holds and ended work. Reasons describe prior decisions. "
                              "Read the exact brief with kind, id, revision. Omit revision for current direction. "
                              "Inspect recorded work with rh_mission_inspect operation=organization, target={kind,id}.",
        }

    def selected(self, *, question=None, contributor=None, group=None):
        """Match the authorized full instructions, including prior holders of continuing work."""
        target = None
        if contributor:
            # Participant identities remain attached to their original work
            # across transfers. Only intersect with inspectable rows in scope.
            participant = self.state.read("participant", contributor, optional=True)
            if participant is None:
                return
            doc = participant["document"]
            target = (("assignment", doc["assignment_id"]) if doc["assignment_id"] else
                      ("responsibility", doc["responsibility_id"]))
        for row in self.rows:
            if group and row["group"] != group:
                continue
            if target is not None and (row["kind"], row["id"]) != target:
                continue
            if question:
                full = self._details(row, complete=True)
                if not any(question.casefold() in full[k].casefold() for k in ("purpose", "reason")):
                    continue
            yield row

    def page(self, after, page_size, *, selected=None):
        if after is not None and (not after[0].startswith(("0/", "1/", "2/"))
                                  or not after[1].startswith(("assignment:", "responsibility:"))):
            raise ValueError("Copy next_after from the prior research_coverage page.")
        rows = [row for row in (self.rows if selected is None else selected)
                if after is None or self._position(row) < after]
        selected = rows[:page_size]
        records = [self._details(row) for row in selected]
        for row in records:
            if row["holder_participant_id"] and row["role"] in {"researcher", "investigation"}:
                row["contributions"] = {
                    "mode": "retrieve",
                    "selection": {"mode": "contributions", "contributor": row["holder_participant_id"],
                                  "purpose": "Find this holder's contributions and possible continuations"},
                }
        return {
            "scope": self.scope, "coverage": "current_snapshot", "limits": self._limits(),
            "state": "present" if selected else "none", "records": records,
            "next_after": self._position(selected[-1]) if len(rows) > page_size else None,
        }

    def overview(self, inheritance):
        # Each preview has independent space. A long dormant tail cannot hide running researchers.
        def preview(role, groups, limit):
            selected = [row for row in self.rows if row["role"] == role and row["group"] in groups]
            selected.sort(key=lambda row: row["changed_at"], reverse=True)
            return [self._details(row) for row in selected[:limit]]

        investigations = preview("investigation", {"running", "blocked", "not_running"}, 4)
        return {
            "counts_by_role": self.counts,
            "running_researchers": preview("researcher", {"running"}, 8),
            "recent_inactive": preview("researcher", {"not_running", "blocked"}, 4),
            **self._investigation_context(inheritance, investigations),
            "limits": self._limits(),
            "details_call": {"operation": "list", "input": {"kind": "research_coverage"}},
            "decisions_call": {"operation": "list", "input": {"kind": "research_decisions"}},
        }

    def _investigation_context(self, inheritance, investigations):
        """Point to the exposed science even without a bet. Maintenance never assigns a bet."""
        from .executive_orientation import retrieval_handle
        from .mission_organization import _covers

        strategy = inheritance.get("current_strategy", {})
        sources = {}
        for field in ("selected_bets", "serious_opportunities"):
            for index, item in enumerate(strategy.get(field, ())):
                refs = item["owner_refs"] if field == "selected_bets" else [item["opportunity_ref"]]
                for ref in refs:
                    sources.setdefault(f"{ref['id']}@{ref['revision']}", []).append((field, index))
        treatments = inheritance.get("scientific_context", {}).get("treatments", ())
        leads, links = [], []
        link_count = 0
        for lead in investigations:
            scopes = self.state.read("responsibility", lead["id"])["document"]["maintenance_scopes"]
            indices = []
            for treatment_index, treatment in enumerate(treatments):
                ref = treatment["context_reference"]
                subject = {"owner_kind": "context", "owner_id": ref["identity"],
                           "treatment_ids": [treatment["treatment_id"]]}
                if not any(_covers(scope, subject) for scope in scopes):
                    continue
                indices.append(treatment_index)
                if not sources:
                    continue
                handles = {retrieval_handle(ref)}
                handles.update(retrieval_handle(source["reference"]) for source in treatment["content"]["sources"]
                               if {"reliance", "recognition"}.intersection(source["roles"]))
                for handle in sorted(handles):
                    for field, index in sources.get(handle, ()):
                        link_count += 1
                        if len(links) < 8:
                            links.append({"investigation_id": lead["id"], "treatment_index": treatment_index,
                                          "field": field, "index": index, "reference": handle})
            leads.append({**lead, "treatment_indices": indices[:4], "treatment_count": len(indices)})
        return {
            "investigations": leads,
            "strategy_links": {
                "matches": links, "total": link_count,
                "basis": "Investigation treatment_indices preview entrusted scientific_context.treatments. "
                         "Read their accounts, qualifications and enclosing omissions. Matches share an exact "
                         "Context or recognition/reliance source with current_strategy. Indices are zero-based "
                         "in this orientation. Maintenance does not establish pursuit.",
            },
        }


class ParticipantMissionInterfaceMixin:
    def admit_participant_runtime(self, *, closeout: bool = False,
                                  admitted_result_digest: str | None = None) -> Mapping[str, Any]:
        """Admit the trusted Host's continuing runtime, not participant science.

        The private Host bridge calls this while holding its runtime exclusion,
        before organization bootstrap or retained-participant recovery. Ordinary
        participant operations still only reissue an already-active writer.
        """
        from .workspace_paths import attest_current_principal

        metadata = self._store.read_metadata()
        admission = self._store.admit_mission_participant_writer(
            mission_id=self._mission_id,
            principal_attestation=attest_current_principal(),
            expected_canonical_authority_digest=str(metadata["canonical_authority_digest"]),
            closeout=closeout, admitted_result_digest=admitted_result_digest,
        )
        if closeout:
            return admission
        # Identify an exact generated predecessor, including after the shared
        # responsibility changed but the stopped native Goal still needs repair.
        # Writer admission itself effects no organizational or scientific write.
        from .mission_organization import GENERATED_ROLE1_MANDATES, ROLE1_MISSION_MANDATE, role1_responsibility_id
        identity = role1_responsibility_id(self._mission_id)
        current = self._store.read_mission_organization_record(self._mission_id, "responsibility", identity)
        if current is None or current["document"]["created_by"] != "host":
            return admission
        mandate = current["document"]["mandate"]
        if mandate not in GENERATED_ROLE1_MANDATES and mandate != ROLE1_MISSION_MANDATE:
            return admission
        initial = current if current["revision"] == 1 else self._store.read_mission_organization_record(
            self._mission_id, "responsibility", identity, revision=1)
        original = initial["document"]["mandate"]
        if original not in GENERATED_ROLE1_MANDATES or mandate not in (original, ROLE1_MISSION_MANDATE):
            return admission
        return {**admission, "role1_mandate_transition": {
            "responsibility_id": identity, "original": original, "current": ROLE1_MISSION_MANDATE,
            "expected": None if mandate == ROLE1_MISSION_MANDATE else {
                "expected_revision": current["revision"], "expected_payload_digest": current["payload_digest"]}}}

    def issue_participant_formal_grant(self, request: Mapping[str, Any], *, binding: Mapping[str, Any],
                                      retained_grant: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
        from .participant_formal import issue_participant_formal_grant
        return issue_participant_formal_grant(self, request, binding=binding, retained_grant=retained_grant)

    def execute_participant_formal(self, request: Mapping[str, Any], *, grant: Mapping[str, Any],
                                   binding: Mapping[str, Any], operation_id: str | None = None) -> Mapping[str, Any]:
        from .participant_formal import execute_participant_formal
        execute = lambda: execute_participant_formal(self, request, grant=grant, binding=binding)
        if request.get("mode") in {"usage", "retrieve"}:
            return execute()
        return self._execute_participant_effect("participant_formal", {
            "request": deep_thaw(request), "grant_id": grant.get("grant_id"),
        }, binding=binding, operation_id=operation_id, execute=execute)

    def open_participant_admission_case(self, request: Mapping[str, Any], *, binding: Mapping[str, Any],
                                        operation_id: str | None = None) -> Mapping[str, Any]:
        from .participant_formal import open_participant_admission_case
        if isinstance(request, Mapping) and set(request) == {"commissioned_intermediate_case"}:
            proposal = request["commissioned_intermediate_case"]
            if not isinstance(proposal, Mapping) or set(proposal) != {"candidate_ref", "intermediate"}:
                raise ValueError("Commissioning requires an exact intermediate Case proposal.")
            return self._execute_participant_effect("open_commissioned_intermediate_case", proposal,
                binding=binding, operation_id=operation_id,
                execute=lambda: open_participant_admission_case(self, proposal, binding=binding, commissioned=True))
        return self._execute_participant_effect("open_participant_admission_case", request,
            binding=binding, operation_id=operation_id,
            execute=lambda: open_participant_admission_case(self, request, binding=binding))

    def _execute_participant_effect(self, operation: str, request: Mapping[str, Any], *,
                                    binding: Mapping[str, Any], operation_id: str | None, execute):
        from .participant_operations import execute_original_participant_operation, OriginalParticipantOperationAlreadyEffective
        from .mission_interface import MissionInterfaceError
        if not isinstance(operation_id, str) or not operation_id:
            raise ValueError("a participant effect requires its original Host operation identity")
        try:
            return execute_original_participant_operation(store=self._store, mission_id=self._mission_id,
                operation_id=operation_id, binding=binding,
                request={"operation": operation, "input": deep_thaw(request)}, execute=execute)
        except OriginalParticipantOperationAlreadyEffective as exc:
            raise MissionInterfaceError("mission_operation_unavailable",
                "This original operation already has committed effects. Recover its retained Host response or inspect original_participant_operation with the same operation ID; do not repeat its effects.") from exc

    def prepare_recovery_source(self, request: Mapping[str, Any], *, recovery_source_acquired=None,
                                recovery_source_cancelled=None, recovery_source_progress=None,
                                recovery_source_finalized=None) -> Mapping[str, Any]:
        from .operational_recovery_source import prepare_recovery_source
        return prepare_recovery_source(self, request,
            recovery_source_acquired=recovery_source_acquired,
            recovery_source_cancelled=recovery_source_cancelled,
            recovery_source_progress=recovery_source_progress,
            recovery_source_finalized=recovery_source_finalized)

    def read_recovery_source(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        from .operational_recovery_source import read_recovery_source
        return read_recovery_source(self, request)

    def reconcile_recovery_source(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        from .operational_recovery_source import reconcile_recovery_source
        return reconcile_recovery_source(self, request)

    def _organization_state(self):
        return self._store.read_mission_organization_state(mission_id=self._mission_id)

    def _participant_authority(self, binding: Mapping[str, Any], *, custody: bool = False) -> ParticipantAuthority:
        with self._store.direct_recovery_read_scope():
            return self._participant_authority_in_snapshot(binding, custody=custody)

    def _participant_authority_in_snapshot(self, binding: Mapping[str, Any], *, custody: bool = False) -> ParticipantAuthority:
        """Resolve current authority within the caller's held read snapshot."""
        from .mission_organization import authorize_participant, authorize_participant_custody, authorize_closeout
        trusted = validated_participant_binding(binding)
        mission = self._require_mission()
        if not custody and (mission["lifecycle"] != "active" or mission["effective"] is not True):
            raise ValueError("Mission is fenced or no longer effective")
        closeout = None if custody else self._store.read_participant_closeout(self._mission_id)
        if closeout is not None:
            if closeout["closeout_terminal"]:
                raise ValueError("Final Strategy closeout is terminal; only original custody and effect recovery remain")
            authorization = authorize_closeout(self._organization_state(), trusted, closeout["admitted_result"])
        else:
            resolver = authorize_participant_custody if custody else authorize_participant
            authorization = resolver(self._organization_state(), trusted)
        metadata = self._store.read_metadata()
        return issue_participant_authority(
            project_id=self.project_id, root_identity=str(metadata["root_identity"]),
            canonical_authority_digest=str(metadata["canonical_authority_digest"]),
            mission_id=self._mission_id, binding=trusted, authorization=authorization,
        )

    def read_organization(self, request: Mapping[str, Any], *, binding: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
        from .mission_organization import organization_usage
        if isinstance(request, Mapping) and request.get("mode") == "usage":
            target = request.get("for_operation")
            if set(request) != {"mode"} and (
                    set(request) != {"mode", "for_operation"} or not isinstance(target, str) or not target.strip()):
                raise ValueError("organization usage accepts an optional operation name")
            if binding is not None:
                self._participant_authority(binding)
            return organization_usage(participant=binding is not None, for_operation=target)
        if isinstance(request, Mapping) and request.get("mode") == "decision_delivery":
            # One bounded read for the Host, never an alternative participant
            # reader. Recipients must re-open their own scoped scientific views.
            if binding is not None or set(request) - {"mode", "since", "after", "page_size"}:
                raise ValueError("decision_delivery is a Host-only read")
            with self._store.direct_recovery_read_scope():
                if "since" not in request:
                    if len(request) != 1:
                        raise ValueError("The initial delivery position accepts only mode.")
                    return {"mission_id": self._mission_id,
                            "project_commit_cut": self._store.read_metadata()["current_project_commit"]}
                from .decision_attention import delivery_page
                size = request.get("page_size", 12)
                if type(size) is not int or not 1 <= size <= 200:
                    raise ValueError("A delivery page_size must be between 1 and 200")
                return delivery_page(self, since=request["since"], after=request.get("after"), page_size=size)
        if not isinstance(request, Mapping) or set(request) - {"mode", "kind", "id", "revision", "after", "page_size", "effect", "participant_id", "request", "action", "materials", "known_proof_progress", "include_formal_correspondence", "correspondence", "focus"}:
            raise ValueError("organization read has an unsupported field")
        if "focus" in request and (request.get("mode") != "list" or
                request.get("kind") not in ("research_decisions", "research_coverage")
                or not isinstance(request["focus"], Mapping)):
            raise ValueError("focus must be an object on a research_decisions or research_coverage list")
        mode = request.get("mode")
        if mode == "formal_correspondence_outcome":
            if binding is not None or set(request) != {"mode", "correspondence"}:
                raise ValueError("formal correspondence handoff is a Host-only read")
            from .formal_correspondence import optional_lookup, read_outcome
            with self._store.direct_recovery_read_scope():
                return {"mission_id": self._mission_id,
                        "outcome": optional_lookup(read_outcome, self, request["correspondence"])}
        if "correspondence" in request or ("include_formal_correspondence" in request and
                (mode != "authorize_communication" or request.get("effect") != "communicate"
                 or request["include_formal_correspondence"] is not True)):
            raise ValueError("formal correspondence can only accompany an authorized send")
        if "known_proof_progress" in request and mode != "mission_execution":
            raise ValueError("Proof progress reuse belongs to the private Mission execution poll")
        if mode == "calculation_materials":
            if set(request) != {"mode", "materials"} or binding is None:
                raise ValueError("material binding read requires exact selections and an authenticated caller")
            return self._read_participant_material_bindings(request["materials"], binding=binding)
        if "materials" in request:
            raise ValueError("material selections belong only to calculation_materials")
        if mode == "a1_visible_source":
            if set(request) != {"mode", "id"} or binding is not None:
                raise ValueError("A1 source lookup requires the exact Host operation without impersonation")
            from .a1_visible_source import read_a1_visible_source
            return read_a1_visible_source(self._store, self._mission_id, request["id"])
        if mode == "execution_authority":
            if (binding is not None or set(request) != {"mode", "id"} or not isinstance(request["id"], str)
                    or not request["id"].strip()):
                raise ValueError("execution authority requires the Host and one exact participant")
            from .mission_organization import _assignment_chain
            with self._store.direct_recovery_read_scope():
                state = self._organization_state()
                participant = state.read("participant", request["id"])
                document = participant["document"]
                rows = [participant]
                if document["assignment_id"] is not None:
                    rows.extend(_assignment_chain(state, document["assignment_id"]))
                responsibility = document["responsibility_id"]
                visited = set()
                while responsibility is not None:
                    if responsibility in visited:
                        raise ValueError("responsibility ancestry is cyclic")
                    visited.add(responsibility)
                    parent = state.read("responsibility", responsibility)
                    rows.append(parent)
                    responsibility = parent["document"]["parent_responsibility_id"]
                return {"mission_id": self._mission_id, "records": [deep_thaw(row) for row in rows]}
        if mode == "original_operation":
            if set(request) != {"mode", "id"} or binding is not None:
                raise ValueError("Host original operation recovery requires its exact ID and no participant impersonation")
            return self._store.read_mission_participant_operation(mission_id=self._mission_id,
                operation_id=request["id"], binding=None, host_action=True)
        if mode in ("prepare_operation", "prepare_host_operation"):
            private = mode == "prepare_host_operation"
            if (set(request) != {"mode", "request"} or not isinstance(request["request"], Mapping)
                    or private != (binding is None)):
                raise ValueError("operation preflight requires the original request and its exact authority")
            from .mission_interface import IntermediateSecondJudgmentUnneeded
            from .formal_assignment import FormalAssignmentError
            from .mission_organization import (
                OrganizationPreconditionConflict, ResearcherDirectionDenied, authorize_inspection,
            )
            with self._store.direct_recovery_read_scope():
                if not private:
                    self._participant_authority_in_snapshot(binding)
                try:
                    if private:
                        proposed = self._store.prepare_organization_operation(
                            self._mission_id, request["request"], None, host_action=True)
                    else:
                        proposed = self._store.prepare_organization_operation(
                            self._mission_id, request["request"], binding)
                except ResearcherDirectionDenied as exc:
                    # The owner checked the exact head and the caller's scope
                    # before this refusal. It is conclusive only in preflight.
                    original = request["request"]
                    if private or original["operation"] not in (
                            "set_work_state", "prepare_successor", "transfer_responsibility"):
                        raise
                    return {"mission_id": self._mission_id, "state": "not_prepared",
                            "operation_id": original["operation_id"], "operation": original["operation"],
                            "error": {"code": exc.code, "reason": exc.reason, "outcome": "not_executed"}}
                except OrganizationPreconditionConflict as exc:
                    original = request["request"]
                    operation = original["operation"]
                    if (operation, exc.reason) not in {
                        ("revise_assignment", "stale_target"),
                        ("set_work_state", "stale_target"),
                        ("prepare_successor", "stale_target"),
                        ("prepare_successor", "identity_in_use"),
                        ("transfer_supervision", "stale_target"),
                        ("balance_supervision", "stale_target"),
                        ("balance_supervision", "succession_pending"),
                        ("provision_supervisor", "identity_in_use"),
                        ("provision_supervisor", "succession_pending"),
                    }:
                        raise
                    # Target freshness is checked before direction authority. Apply the
                    # current read policy in this same snapshot before disclosing a conflict.
                    value = original["input"]
                    if operation == "transfer_supervision":
                        # Core checked Role1 and all selector shapes before the first
                        # expected head. A stale group requires rereading the whole selection.
                        state = self._organization_state()
                        for root in (value, *value.get("additional_assignments", ())):
                            authorize_inspection(state, binding, "assignment", root["assignment_id"])
                    elif operation == "revise_assignment":
                        # A moved family may no longer belong to the caller. A
                        # researcher can inspect its own work but cannot redirect
                        # itself. Preserve the separate formal refusal path.
                        state = self._organization_state()
                        identity = value["assignment_id"]
                        actor = authorize_inspection(state, binding, "assignment", identity)
                        target = state.read("assignment", identity)["document"]
                        if (actor["role"] not in {"role1", "executive"} or target["role"] != "researcher"
                                or "formal_scope" in value):
                            raise
                    elif not private:
                        authorize_inspection(self._organization_state(), binding, value["target_kind"], value["target_id"])
                    return {"mission_id": self._mission_id, "state": "not_prepared",
                            "operation_id": original["operation_id"], "operation": operation,
                            "error": {"code": exc.code, "reason": exc.reason, "outcome": "not_executed"}}
                except FormalAssignmentError as exc:
                    return {"mission_id": self._mission_id, "state": "not_prepared",
                            "operation_id": request["request"]["operation_id"], "operation": request["request"]["operation"],
                            "error": {"code": exc.code, "outcome": "not_executed",
                                      **({"revision": exc.revision} if exc.revision is not None else {})}}
                except IntermediateSecondJudgmentUnneeded as exc:
                    return {"mission_id": self._mission_id, "state": "not_prepared",
                            "operation_id": request["request"]["operation_id"], "operation": request["request"]["operation"],
                            "error": {"code": exc.code, "outcome": "not_executed",
                                      **({"review_handle": exc.review_handle} if exc.review_handle is not None else {})}}
                return {"mission_id": self._mission_id, "state": "proposed_only",
                        "operation_id": request["request"]["operation_id"],
                        "operation": request["request"]["operation"],
                        "source_project_commit": self._store.read_metadata()["current_project_commit"],
                        "proposed_result": deep_thaw(proposed.result),
                        "proposed_changes": [{"record_kind": item.record_kind, "record_id": item.record_id,
                            "expected_revision": item.expected_revision, "expected_payload_digest": item.expected_payload_digest,
                            "document": deep_thaw(item.document)} for item in proposed.writes],
                        "permission_effect": "none", "commit_requires_fresh_authority": True}
        if mode == "mission_execution":
            if set(request) - {"mode", "known_proof_progress"} or binding is not None:
                raise ValueError("Mission execution read is an exact Host-only read")
            from .proof_stage import host_proof_progress_in_snapshot, valid_proof_progress_key
            if "known_proof_progress" in request and not valid_proof_progress_key(request["known_proof_progress"]):
                raise ValueError("Proof progress key must be a lowercase SHA256")
            from .executive_orientation import current_strategy_in_snapshot
            with self._store.direct_recovery_read_scope():
                metadata = self._store.read_metadata()
                mission_ref, _ = self._resolve_owner_selector({"id": f"mission:{self._mission_id}"})
                mission = self._read_recovery_owner_revision(kind="mission", identity=self._mission_id,
                                                            revision=int(mission_ref["revision"]))
                strategy = current_strategy_in_snapshot(self, mission)
                closeout = self._store.read_participant_closeout(self._mission_id)
                return {"mission_id": self._mission_id, "project_commit": metadata["current_project_commit"],
                        "effective": mission["document"]["effective"], "lifecycle": mission["document"]["lifecycle"],
                        "mission_ref": deep_thaw(mission_ref), "strategy_ref": deep_thaw(strategy.to_reference()),
                        "mission_continuation": strategy.record.document["mission_continuation"],
                        "admitted_result": None if closeout is None else deep_thaw(closeout["admitted_result"]),
                        "admitted_result_digest": None if closeout is None else closeout["admitted_result_digest"],
                        "closeout_terminal": False if closeout is None else closeout["closeout_terminal"],
                        **host_proof_progress_in_snapshot(self._store, self._mission_id, metadata,
                                                          request.get("known_proof_progress"))}
        if "request" in request:
            raise ValueError("nested operation request belongs only to operation preflight")
        if mode == "authorize_execution_control":
            if set(request) != {"mode", "id", "action"} or binding is None:
                raise ValueError("execution control requires an exact target, action and authenticated caller")
            from .mission_organization import authorize_execution_control
            with self._store.direct_recovery_read_scope():
                self._participant_authority_in_snapshot(binding)
                facts = authorize_execution_control(self._organization_state(), binding, request["id"], request["action"])
                return {"mission_id": self._mission_id, "authorization": deep_thaw(facts)}
        if "action" in request:
            raise ValueError("action belongs only to execution control authorization")
        if mode == "workspace_binding":
            if set(request) != {"mode"} or binding is not None:
                raise ValueError("workspace binding is an exact Host-only read")
            metadata = self._store.read_metadata()
            return {"mission_id": self._mission_id,
                    "workspace_root_identity": str(metadata["root_identity"]),
                    "canonical_authority_digest": str(metadata["canonical_authority_digest"])}
        if mode == "authorize_communication":
            if set(request) - {"include_formal_correspondence"} != {"mode", "kind", "id", "effect"} or binding is None:
                raise ValueError("communication authorization requires exact target, effect and authenticated caller")
            from .mission_organization import authorize_communication, personal_message_disposition
            with self._store.direct_recovery_read_scope():
                self._participant_authority_in_snapshot(binding)
                state = self._organization_state()
                facts = authorize_communication(state, binding,
                    request["kind"], request["id"], effect=request["effect"])
                result = {"mission_id": self._mission_id, "authorization": deep_thaw(facts)}
                if request["kind"] == "participant" and request["effect"] in {"communicate", "inspect"}:
                    disposition = personal_message_disposition(state, request["id"])
                    if disposition is not None:
                        result["personal_recipient"] = disposition
                if request.get("include_formal_correspondence"):
                    from .formal_correspondence import capture_scope, optional_lookup
                    scope = optional_lookup(capture_scope, self, facts, request["kind"], request["id"])
                    if scope is not None:
                        result["formal_correspondence"] = scope
                return result
        if "effect" in request:
            raise ValueError("effect belongs only to communication authorization")
        with self._store.direct_recovery_read_scope():
            return self._read_organization_records_in_snapshot(request, binding=binding)

    def _read_organization_records_in_snapshot(self, request: Mapping[str, Any], *, binding: Mapping[str, Any] | None) -> Mapping[str, Any]:
        """Compose exact/list/inspection reads inside one current authority cut."""
        from .mission_organization import ORGANIZATION_KINDS, authorize_inspection
        mode = request.get("mode")
        if mode not in {"read", "list", "inspect"}:
            raise ValueError("organization read mode must be usage, read, list or inspect")
        kind = request.get("kind")
        coverage = mode == "list" and kind == "research_coverage"
        a1_reviews = mode == "list" and kind == "a1_reviews"
        decisions = mode == "list" and kind == "research_decisions"
        if kind is not None and not (coverage or decisions or a1_reviews) and kind not in ORGANIZATION_KINDS:
            raise ValueError("organization read kind is invalid")
        if mode == "inspect" and kind not in {"responsibility", "assignment", "participant"}:
            raise ValueError("inspection targets a continuing responsibility, assignment or actual participant")
        selected_participant = request.get("participant_id")
        if "participant_id" in request and (mode != "inspect" or not isinstance(selected_participant, str) or not selected_participant):
            raise ValueError("participant_id selects an exact participant within an inspection target")
        page_size = request.get("page_size", 12 if coverage or decisions else 50)
        if type(page_size) is not int or not 1 <= page_size <= 200:
            raise ValueError("organization page_size must be between 1 and 200")
        after = request.get("after")
        if after is not None and (not isinstance(after, list) or len(after) != 2 or not all(isinstance(v, str) for v in after)):
            raise ValueError("organization after must be the prior page's next_after pair")
        if a1_reviews:
            from .proof_stage import a1_review_page
            if set(request) - {"mode", "kind", "after", "page_size"}:
                raise ValueError("a1_reviews accepts only page_size and after")
            authority = self._participant_authority_in_snapshot(binding) if binding is not None else None
            if authority is None or authority.role not in {"role1", "candidate_a1_reviewer"}:
                raise PermissionError("a1_reviews requires current Role1 or an assigned A1 reviewer")
            facts = authority.material["authorization"]
            if not facts["current_holder"] or facts["preparing"] or facts["work_disposition"] != "continue":
                raise PermissionError("a1_reviews requires current effective work")
            reviewer_target = facts["formal_scope"]["target"] if authority.role == "candidate_a1_reviewer" else None
            return a1_review_page(self._store, self._mission_id, after, page_size, reviewer_target=reviewer_target)
        if coverage or decisions:
            if set(request) - {"mode", "kind", "after", "page_size", "focus"}:
                raise ValueError(f"unsupported list field for {kind}")
            if binding is None:
                raise PermissionError(f"{kind} requires an authenticated executive")
            authority = self._participant_authority_in_snapshot(binding)
            personal = (decisions and request.get("focus", {}).get("view") in ("affected", "connections"))
            if not (authority.role in {"role1", "executive"} or personal and authority.role == "researcher"):
                raise PermissionError(f"{kind} requires Role1 or an investigation executive"
                                      + (" or a current researcher for this view" if personal else ""))
            if personal:
                facts = authority.material["authorization"]
                if not facts["current_holder"] or facts["preparing"] or facts["work_disposition"] != "continue":
                    raise PermissionError("Affected work and connections require a current effective holder")
            if decisions:
                from .research_decisions import decision_page_in_snapshot
                return decision_page_in_snapshot(self, after=after, page_size=page_size,
                                                 focus=request.get("focus"), authority=authority)
            view = _ResearchCoverage(self, authority, _work_in_snapshot(self, authority))
            page = (view.supervision_page(authority, request["focus"], after, page_size)
                    if "focus" in request else view.page(after, page_size))
            # Use the same authorized snapshot as the brief. Directing a
            # researcher still requires current authority at commit.
            facts = authority.material["authorization"]
            directing = (facts["current_holder"] and not facts["preparing"]
                         and facts["work_disposition"] == "continue")
            for row in page["records"]:
                if row["kind"] != "assignment" or row["role"] != "researcher":
                    continue
                if authority.role == "role1" or (
                        directing and row["responsibility_id"] == authority.responsibility_id
                        and (row["work_disposition"] == "continue" or row["id"] in view.resumable)):
                    work = view.work["assignment", row["id"]]
                    row["payload_digest"] = work.payload_digest
                    row["parent_assignment_id"] = work.document["parent_assignment_id"]
            if authority.role == "role1":
                page["supervision_responsibilities"] = [
                    {"id": key, "revision": work.revision, "payload_digest": work.payload_digest,
                     "holder_participant_id": work.document["current_holder_participant_id"],
                     "holder_execution_state": work.holder_state,
                     "active_researchers": len(view.supervision.get(key, ()))}
                    for (record_kind, key), work in sorted(view.work.items())
                    if record_kind == "responsibility" and work.document["lifecycle"] == "active"
                ]
                page["supervision_usage"] = {"operation": "usage", "input": {"for_operation": "transfer_supervision"}}
            return {"mission_id": self._mission_id, **page,
                    "project_commit_cut": self._store.read_metadata()["current_project_commit"]}
        state = self._organization_state()
        facts = None
        if binding is not None:
            facts = self._participant_authority_in_snapshot(binding).material["authorization"]
        if mode in {"read", "inspect"}:
            if kind is None or not isinstance(request.get("id"), str) or not request["id"]:
                raise ValueError("exact organization read requires kind and id")
            authorization = None
            if binding is not None:
                authorization = authorize_inspection(state, binding, kind, request["id"])
            row = self._store.read_mission_organization_record(
                mission_id=self._mission_id, record_kind=kind, record_id=request["id"],
                revision=request.get("revision"),
            )
            rows = [] if row is None else [deep_thaw(row)]
            if mode == "inspect":
                if request.get("revision") is not None:
                    raise ValueError("inspection selects current membership, not a historical revision")
                if row is None:
                    return {"mission_id": self._mission_id, "state": "absent", "target": None,
                            "authorization": authorization, "records": [], "next_after": None}
                if selected_participant is not None:
                    if after is not None or "page_size" in request:
                        raise ValueError("exact participant inspection is not a membership page")
                    from .mission_organization import _assignment_chain
                    candidate = state.read("participant", selected_participant)
                    participant = candidate["document"]
                    belongs = (kind == "participant" and selected_participant == request["id"]
                        or kind == "responsibility" and participant["responsibility_id"] == request["id"]
                        or kind == "assignment" and participant["assignment_id"] is not None
                        and participant["responsibility_id"] == row["document"]["responsibility_id"]
                        and request["id"] in {entry["document"]["record_id"] for entry in _assignment_chain(state, participant["assignment_id"])})
                    if not belongs:
                        raise PermissionError("selected participant is outside the actual inspection target")
                    page = {"records": [candidate], "next_after": None}
                elif kind == "participant":
                    page = {"records": rows if after is None or (kind, request["id"]) > tuple(after) else [], "next_after": None}
                else:
                    page = self._store.read_mission_organization_page(mission_id=self._mission_id,
                        record_kind="participant", scope_kind=kind, scope_id=request["id"],
                        after=after, page_size=page_size)
                executions = []
                for candidate in page["records"]:
                    if binding is not None:
                        authorize_inspection(state, binding, "participant", candidate["record_id"])
                    executions.append(deep_thaw(candidate))
                result = {"mission_id": self._mission_id, "state": "present", "target": deep_thaw(row),
                          "authorization": deep_thaw(authorization), "records": executions,
                          "next_after": deep_thaw(page["next_after"]),
                          "coverage": "current_membership_with_retained_participant_identity"}
                if binding is not None and executions:
                    result["direction_context"] = {
                        "meaning": "Membership includes retained identities. Opening briefs describe the original launch. "
                                   "Read the assignment or responsibility without revision for its current holder and direction. "
                                   "Respect holds and ended work."}
                return result
            if after is not None or "page_size" in request:
                raise ValueError("exact organization read is not a page")
            result = {"mission_id": self._mission_id, "records": rows, "next_after": None,
                      "state": "absent" if row is None else "present"}
            if binding is not None and row is not None:
                # authorize_inspection resolved this head in the same Store snapshot.
                # Keep every signed row and recovery response in its original shape.
                current = state.read(kind, request["id"]) if request.get("revision") is not None else row
                context = _direction_context(row, current)
                if context:
                    return {"direction_context": context, **result}
            return result
        if request.get("revision") is not None or request.get("id") is not None:
            raise ValueError("organization list cannot select an exact revision or id")
        scope_kind = scope_id = None
        if facts is not None and facts["role"] != "role1":
            scope_kind = "responsibility" if facts["assignment_id"] is None else "assignment"
            scope_id = facts["responsibility_id"] if facts["assignment_id"] is None else facts["assignment_id"]
        page = self._store.read_mission_organization_page(mission_id=self._mission_id,
            record_kind=kind, after=after, page_size=page_size, scope_kind=scope_kind, scope_id=scope_id)
        rows = []
        for row in page["records"]:
            if binding is not None:
                authorize_inspection(state, binding, row["record_kind"], row["record_id"])
            rows.append(deep_thaw(row))
        result = {"mission_id": self._mission_id, "records": rows,
                  "next_after": deep_thaw(page["next_after"]),
                  "state": "present" if rows else "none",
                  "coverage": "current_snapshot", "project_commit_cut": self._store.read_metadata()["current_project_commit"]}
        if binding is not None and any(_has_retained_direction(row) for row in rows):
            result["direction_context"] = {
                "meaning": "Current records include history. Launch notes are one-time context. Retired holders and "
                           "ended work carry no current direction. Check the effective appointment and all holds."}
        return result

    def _read_participant_material_bindings(self, materials: Any, *, binding: Mapping[str, Any]) -> Mapping[str, Any]:
        """Read retained source facts, never certify an arbitrary calculation."""
        from .workspace_store import RawCaptureArtifactUnavailableError, StaleCommandError
        if not isinstance(materials, (list, tuple)):
            raise ValueError("materials must be exact reference/identity selections")
        selections = []
        for item in materials:
            if (not isinstance(item, Mapping) or not {"reference", "identity"}.issubset(item)
                    or set(item) - {"reference", "identity", "include_text"}
                    or not isinstance(item["reference"], str) or not item["reference"]
                    or not isinstance(item["identity"], str) or not item["identity"]
                    or type(item.get("include_text", False)) is not bool):
                raise ValueError("material selection has the wrong closed shape")
            selections.append(item)
        with self._store.direct_recovery_read_scope():
            self._participant_authority_in_snapshot(binding)
            results = []
            inline_bytes_remaining = 65536
            for item in selections:
                selected = {"reference": item["reference"], "requested_identity": item["identity"]}
                if not item["reference"].startswith("capture-artifact:"):
                    results.append({**selected, "state": "unsupported_reference"})
                    continue
                try:
                    capture_id, ordinal = self._parse_raw_capture_artifact_identity(item["reference"][len("capture-artifact:"):])
                except ValueError:
                    results.append({**selected, "state": "unsupported_reference"})
                    continue
                try:
                    descriptor = self._store.read_raw_capture_artifact_binding(cas=self._cas,
                        mission_id=self._mission_id, capture_id=capture_id, artifact_ordinal=ordinal)
                    actual_identity = "sha256:" + descriptor["blob_sha256"]
                    result = {**selected, "state": "bound" if item["identity"] == actual_identity else "identity_mismatch",
                              "actual_identity": actual_identity, "binding": deep_thaw(descriptor)}
                    if item.get("include_text", False) and result["state"] == "bound":
                        if descriptor["byte_length"] > inline_bytes_remaining:
                            result["text_unavailable_reason"] = "exceeds_inline_byte_budget"
                        else:
                            actual, content = self._store.read_raw_capture_artifact_bytes(cas=self._cas,
                                mission_id=self._mission_id, capture_id=capture_id, artifact_ordinal=ordinal)
                            if actual["blob_sha256"] != descriptor["blob_sha256"] or len(content) != descriptor["byte_length"]:
                                raise ValueError("immutable artifact content differs from its retained identity")
                            result["content_rehashed"] = True
                            inline_bytes_remaining -= len(content)
                            try:
                                result["text"] = content.decode("utf-8", errors="strict")
                            except UnicodeDecodeError:
                                result["text_unavailable_reason"] = "not_utf8"
                    results.append(result)
                except RawCaptureArtifactUnavailableError as exc:
                    results.append({**selected, "state": "unavailable", "reason": str(exc.disposition)})
                except (StaleCommandError, LookupError):
                    results.append({**selected, "state": "unavailable", "reason": "not_found"})
            return {"mission_id": self._mission_id, "project_commit_cut": self._store.read_metadata()["current_project_commit"],
                    "materials": results, "claim_scope": "exact retained artifact identity and custody; not execution use, stop/resume correctness or scientific suitability"}

    def execute_organization_operation(self, request: Mapping[str, Any], *, binding: Mapping[str, Any] | None = None,
                                       host_action: bool = False) -> Mapping[str, Any]:
        if type(host_action) is not bool:
            raise ValueError("host_action must be an authenticated bridge route")
        if not host_action and binding is None:
            raise PermissionError("agent organization actions require their actual participant binding")
        if binding is not None:
            validated_participant_binding(binding)
        metadata = self._store.read_metadata()
        outcome = self._store.commit_mission_organization_operation(
            mission_id=self._mission_id, request=request, binding=binding, host_action=host_action,
            lease=self._writer_lease(), actor="rh-mission-host" if host_action else "mission-participant:" + binding["participant_id"],
            expected_canonical_authority_digest=str(metadata["canonical_authority_digest"]),
        )
        result = deep_thaw(outcome.result)
        receipt = result["result"]["organization"]
        return {"status": "completed", "operation_id": request["operation_id"],
                "operation": request["operation"], "result": receipt["result"],
                "changes": receipt["changes"],
                "replayed": outcome.replayed}

    def original_participant_operation(self, operation_id: str, *, binding: Mapping[str, Any]) -> Mapping[str, Any]:
        validated_participant_binding(binding)
        return self._store.read_mission_participant_operation(
            mission_id=self._mission_id, operation_id=operation_id, binding=binding,
        )

    def _organization_summary_in_snapshot(self, authority: ParticipantAuthority,
                                          inheritance: Mapping[str, Any]) -> dict[str, Any] | None:
        if authority.role not in {"role1", "executive"}:
            return None
        work = _work_in_snapshot(self, authority)
        coverage = _ResearchCoverage(self, authority, work)
        scoped_rids = {identity for kind, identity in work if kind == "responsibility"}

        def empty_counts() -> dict[str, Any]:
            return {
                "active_by_holder_state": {"running": 0, "suspended": 0, "stopped": 0, "other": 0},
                "suspended": 0,
                "completed": 0,
                "withdrawn": 0,
            }

        def record_assignment(bucket: dict[str, Any], lifecycle: str, holder_exec_state: str | None) -> None:
            if lifecycle == "active":
                state_key = holder_exec_state if holder_exec_state in {"running", "suspended", "stopped"} else "other"
                bucket["active_by_holder_state"][state_key] += 1
            elif lifecycle in {"suspended", "completed", "withdrawn"}:
                bucket[lifecycle] += 1

        resp_counts: dict[str, dict[str, Any]] = {rid: empty_counts() for rid in scoped_rids}
        resp_researcher_counts: dict[str, dict[str, Any]] = {rid: empty_counts() for rid in scoped_rids}
        assignments_by_role: dict[str, dict[str, Any]] = {}
        dispositions = {row["id"]: row["work_disposition"] for row in coverage.rows
                        if row["role"] == "researcher" and row["lifecycle"] == "active"}
        active_non_stopped: list[dict[str, Any]] = []
        active_stopped_count = 0

        for (kind, aid), item in work.items():
            if kind != "assignment":
                continue
            doc = item.document
            resp_id = doc["responsibility_id"]
            role, lifecycle = doc["role"], doc["lifecycle"]
            holder_id = doc["current_holder_participant_id"]
            holder_exec_state = item.holder_state
            created_at = item.created_at
            if resp_id in resp_counts:
                record_assignment(resp_counts[resp_id], lifecycle, holder_exec_state)
                if role == "researcher":
                    record_assignment(resp_researcher_counts[resp_id], lifecycle, holder_exec_state)
            if role:
                role_bucket = assignments_by_role.setdefault(role, empty_counts())
                record_assignment(role_bucket, lifecycle, holder_exec_state)
            if lifecycle == "active":
                if holder_exec_state == "stopped":
                    active_stopped_count += 1
                else:
                    active_non_stopped.append({
                        "assignment_id": aid,
                        "role": role,
                        "responsibility_id": resp_id,
                        "holder_participant_id": holder_id,
                        "holder_execution_state": holder_exec_state,
                        "created_at": created_at,
                        **({"work_disposition": dispositions[aid]} if role == "researcher" else {}),
                    })

        active_non_stopped.sort(key=lambda item: (item["created_at"], item["assignment_id"]))
        resp_entries: list[dict[str, Any]] = []
        for rid in sorted(scoped_rids):
            item = work["responsibility", rid]
            doc = item.document
            supervised = coverage.supervision.get(rid, ())
            holder_id = doc["current_holder_participant_id"]
            holder_exec_state = item.holder_state
            resp_entries.append({
                "responsibility_id": rid,
                "lifecycle": str(doc.get("lifecycle") or ""),
                "holder_participant_id": holder_id,
                "holder_execution_state": holder_exec_state,
                "governed_assignments": resp_counts[rid],
                "governed_researchers": resp_researcher_counts[rid],
                "supervision_researchers": len(supervised),
                "supervision_stopped": sum(row["holder_execution_state"] == "stopped" for row in supervised),
            })
        return {
            "scope": coverage.scope,
            "research_coverage": coverage.overview(inheritance),
            "responsibilities": resp_entries,
            "assignments_by_role": {role: assignments_by_role[role] for role in sorted(assignments_by_role)},
            "active_non_stopped_assignments": active_non_stopped,
            "active_stopped_assignment_count": active_stopped_count,
        }

    def participant_orientation(self, *, binding: Mapping[str, Any]) -> Mapping[str, Any]:
        from .executive_orientation import executive_orientation_in_snapshot
        with self._store.direct_recovery_read_scope():
            authority = self._participant_authority_in_snapshot(binding)
            inheritance = deep_thaw(executive_orientation_in_snapshot(self))
            organization_summary = self._organization_summary_in_snapshot(authority, inheritance)
            # The old checkpoint remains truthful historical material. It does
            # not appoint this holder or demand a new global terminal cycle.
            return {"schema_version": "mathematical_research.participant_orientation.v1",
                    "mission_id": self._mission_id, "participant": authority.to_mapping(),
                    "scientific_inheritance": inheritance,
                    "organization": self._read_organization_records_in_snapshot({"mode": "read", "kind": "responsibility",
                                                           "id": authority.responsibility_id}, binding=binding),
                    "organization_summary": organization_summary,
                    "continuity": "continuing_responsibility",
                    "historical_checkpoint_is_current_authority": False}

    def execute_participant_semantic_operation(self, request: Mapping[str, Any], *, binding: Mapping[str, Any],
                                             participant_query_context: Mapping[str, Any] | None = None,
                                             operation_id: str | None = None) -> Mapping[str, Any]:
        if request.get("operation") == "checkpoint":
            raise ValueError("participant continuity uses scoped responsibility and execution operations, not a global Executive Epoch checkpoint")
        from .mission_operation_contract import validate_semantic_request, MissionOperationContractError
        from .participant_operations import execute_original_participant_operation, OriginalParticipantOperationAlreadyEffective

        def execute():
            authority = self._participant_authority(binding)
            return self.execute_semantic_operation(
                request, executive_epoch_id=None, root_query_context=participant_query_context,
                _participant_authority=authority,
            )

        try:
            validate_semantic_request(request, participant=True)
        except MissionOperationContractError:
            return execute()
        if request["operation"] in {"orient", "retrieve"}:
            return execute()
        if not isinstance(operation_id, str) or not operation_id:
            raise ValueError("a participant scientific effect requires its original Host operation identity")
        try:
            return execute_original_participant_operation(store=self._store, mission_id=self._mission_id,
                operation_id=operation_id, binding=binding, request=request, execute=execute)
        except OriginalParticipantOperationAlreadyEffective:
            from .mission_interface import _semantic_result
            return _semantic_result(str(request["operation"]), error_code="mission_operation_unavailable",
                error_message="This original operation already has committed effects. Recover its retained Host response or inspect original_participant_operation with the same operation ID; do not re-author or replay the whole request.",
                unavailable=True)

    def execute_participant_research_read(self, request: Mapping[str, Any], *, binding: Mapping[str, Any],
                                        participant_query_context: Mapping[str, Any]) -> Mapping[str, Any]:
        from .mission_operation_contract import validate_research_read_request, RESEARCH_SOURCE_FAMILIES, research_read_selection_schema
        from .mission_retrieval import research_retrieve
        parsed = validate_research_read_request(request)
        with operation_timing_stage("research_snapshot"), ExitStack() as snapshot:
            snapshot.enter_context(self._store.direct_recovery_read_scope())
            with operation_timing_stage("read_authority"):
                authority = self._participant_authority_in_snapshot(binding)
            if parsed["mode"] == "usage":
                from .discovery_collections import participant_wait, usage_collections
                cut = int(self._store.read_root_retrieval_cut()["project_commit"])
                result = {"collections": usage_collections(self, cut, wait=participant_wait(self, snapshot, authority)),
                          "selection_schema": deep_thaw(research_read_selection_schema()),
                          "source_families": list(RESEARCH_SOURCE_FAMILIES),
                          "exact_read_guide": {"usage_call": {"mode": "usage", "topics": ["reads"]}},
                          "authority": "Shared scientific reading does not grant maintenance, direction, formal review, Admission or execution control."}
                if "reads" in parsed.get("topics", ()):
                    result["exact_read_guide"]["code_mode"] = _EXACT_SCIENTIFIC_READ_EXAMPLE
                    result["exact_read_guide"]["published_research"] = (
                        'Use read or internal search to recover known work. For unfamiliar methods, '
                        'describe the step across fields, for example {"mode":"retrieve","selection":{"mode":"discover",'
                        '"page_size":3,"purpose":"Find a uniform argument",'
                        '"query":"A bound holds for each parameter separately. What controls the error uniformly as it grows?"}}. '
                        'Replace the question and purpose. Multi-collection exploration pairs text and vector previews. '
                        'For deeper vector ranking choose matching="description". For quick leads with description '
                        'or combined use ranking_depth="preview" even on a single reader. Check group and other_method separately. '
                        'Choose collection for a single reader or collections for a subset. Without either, '
                        'corpora ["internal"] stays within project work and ["external"] searches project and shared '
                        'literature without earlier Missions. Select mission-archive explicitly to inspect prior work alone. '
                        'Each discover_batch query selects its scope and matching. '
                        'Set one purpose on the outer selection. Use coverage.collections item_offset and item_count '
                        'to slice items. Pass each result.coverage.resume as selection to retrieve outstanding '
                        'bound pages together. For one method, use its selection and next_cursor as cursor. '
                        'Use delivery="complete" to wait and discovery_status for full coverage. '
                        'Follow hit.read, passage_navigation and known_notices[].target_resolution.read to check '
                        'exact material and corrections. No scientific standing or authority transfers. '
                        'For working mathematics use {"mode":"retrieve","selection":{"mode":"compare",'
                        '"purpose":"Compare assumptions and possible limits","ids":["evidence:example@1",'
                        '"candidate:example@2"]}}. Replace ids with actual handles. Supply query to look '
                        'for suggestions with or without named inputs. An overlap or analogy needs an argument. '
                        'Use {"mode":"retrieve","selection":{"mode":"contributions","purpose":"Trace a '
                        'construction","id":"evidence:example@1","direction":"incoming"}}. For outgoing '
                        'links change direction. For a contributor or a question replace id and direction '
                        'with contributor (exact participant ID) or query. A reference can be a correction.')
            else:
                result, cut = research_retrieve(
                    self, parsed["selection"], caller={"mission_id": self._mission_id, **deep_thaw(authority.binding)},
                    research_query_context=participant_query_context, participant_snapshot=(snapshot, authority),
                )
            page_images = result.pop("page_images", None)
            return {"schema_version": "mathematical_research.participant_research_read_result.v1",
                    "mission_id": self._mission_id, "participant_id": authority.participant_id,
                    "execution_id": authority.execution_id, "native_thread_id": authority.native_thread_id,
                    "mode": parsed["mode"], "project_commit_cut": cut, "result": result,
                    **({"page_images": page_images} if page_images is not None else {})}

    def share_participant_files(self, request: Mapping[str, Any], *, binding: Mapping[str, Any],
                                workspace_root: str, operation_id: str,
                                admit_pack: Callable[[], bool] | None = None) -> Mapping[str, Any]:
        from .participant_file_transfer import share_participant_files
        return share_participant_files(self, request, binding=binding, workspace_root=workspace_root,
                                       operation_id=operation_id, admit_pack=admit_pack)

    def capture_participant_material_observation(self, observation: Mapping[str, Any], *, binding: Mapping[str, Any]) -> Mapping[str, Any]:
        from .mission_evidence import RawCaptureArtifactInput, prepare_raw_capture, commit_raw_capture
        authority = self._participant_authority(binding, custody=True)
        required = {"observation_id", "material_kind", "content"}
        if (not isinstance(observation, Mapping)
                or set(observation) not in (required, required | {"native_lineage"})):
            raise ValueError("participant material observation has the wrong closed shape")
        material_kind, content = observation["material_kind"], observation["content"]
        if material_kind not in {"assignment", "output"} or not isinstance(content, str):
            raise ValueError("participant observation requires exact assignment or output text")
        identity = observation["observation_id"]
        if not isinstance(identity, str) or not identity:
            raise ValueError("participant observation identity is absent")
        lineage = observation.get("native_lineage")
        if "native_lineage" in observation:
            # The trusted Host supplies observed native topology. It is capture
            # provenance, not a child participant binding or scientific grant.
            if (not isinstance(lineage, Mapping)
                    or set(lineage) != {"root_thread_id", "parent_thread_id", "child_thread_id"}
                    or any(not isinstance(value, str) or not value or value.strip() != value
                           for value in lineage.values())
                    or lineage["root_thread_id"] != authority.native_thread_id
                    or (lineage["child_thread_id"] == lineage["root_thread_id"]
                        and lineage["parent_thread_id"] != lineage["root_thread_id"])
                    or (lineage["child_thread_id"] != lineage["root_thread_id"]
                        and lineage["parent_thread_id"] == lineage["child_thread_id"])):
                raise ValueError("participant observation native lineage differs from its custody root")
        record = prepare_raw_capture(
            self._store, mission_id=self._mission_id, executive_epoch_id=None,
            capture_kind=material_kind, observation_id=identity,
            assignment_id=authority.assignment_id or authority.native_thread_id,
            provenance={"bridge": "managed_participant_observation", **deep_thaw(authority.binding),
                        "responsibility_id": authority.responsibility_id, "assignment_id": authority.assignment_id,
                        "observation_id": identity, "material_kind": material_kind,
                        **({"native_lineage": deep_thaw(lineage)} if lineage is not None else {})},
            artifacts=(RawCaptureArtifactInput(role="native_" + material_kind,
                       logical_name=hashlib.sha256(identity.encode()).hexdigest() + ".txt",
                       content_bytes=content.encode("utf-8"), media_type="text/plain", encoding="utf-8"),),
        )
        commit_raw_capture(self._store, cas=self._cas, record=record, lease=self._writer_lease(),
                           actor=authority_actor(authority), participant_authority=authority)
        return {"material_id": "capture:" + record.capture_id, "revision": 1,
                "custody_status": "store_cas_verified", "canonical_effect": "none"}
