"""Install the initial independent scientific Context before the first Mission Host starts."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .canonical_snapshot import load_canonical_snapshot
from .context_revision import _validate_first_class_context_document
from .evidence_store import EvidenceCAS
from .mission_interface import MissionInterface
from .mission_owner import BSD_MISSION_PURPOSE, owner_genesis_command_id, successor_mission_contract
from .mission_preparation import CHARTER_MISSIONS, MISSION_ID
from .research_model import deep_thaw
from .scientific_target import BSD
from .workspace_paths import WorkspacePaths, attest_current_principal
from .workspace_schema import IdentityKind, RevisionRef, TypedWorkspaceId
from .workspace_store import WorkspaceIntegrityError, WorkspaceStore


def bsd_opening_context(state: Mapping[str, Any]) -> dict[str, Any]:
    target = state["target"]
    source = next(item for item in state["sources"] if item["id"] == target["source_ref"])
    document = {
        "schema_version": 3, "kind": "first_class_context",
        "project_id": BSD.project_id, "mission_id": MISSION_ID, "context_id": "context.bsd.scientific",
        "purpose": "Preserve mathematical results, their scope, and the questions they leave open across changes in Strategy.",
        "question": BSD.statement + " Can this equality be proved for all such curves, or can its universal claim be refuted?",
        "treatments": {
            "rank-conjecture": {
                "question": "What establishes a proof or disproof of rank BSD?",
                "account": f"{BSD_MISSION_PURPOSE['proof_standard']} "
                           f"Read canonical:claims/{target['id']}@0 for the exact target and the Mission's proof standard. "
                           f"{source['author']}, {source['title']}, {source['locator']}: {source['url']}.",
                "qualifications": [target["related_refinement"]], "sources": [],
            },
            "higher-rank-opening": {
                "question": "Which parts of a rigorously known rank-two calculation extend to families?",
                "account": "For the curve 389.a1, separate independence of points, an algebraic rank upper "
                           "bound, and certified nonvanishing of the second derivative. Identify which "
                           "step in a proposed family needs a new argument. In the opposite direction, "
                           "ask when analytic or Selmer data force independent rational points.",
                "qualifications": ["This is a possible opening. Role1 can choose any route or family.",
                                   "A Selmer dimension alone need not be the Mordell–Weil rank."],
                "sources": [],
            },
        },
        "exposed_treatments": [],
        "known_omissions": ["No argument for all higher-rank curves or rigorously verified counterexample has been supplied."],
        "restricted_uses": ["A finite collection of agreeing curves establishes the rank equality for a larger family only with a proved reduction."],
        "restrictions": [],
        "independence_treatment": {"method": "Preserve hypotheses, normalization, independent checks and unresolved implications."},
    }
    _validate_first_class_context_document(document)
    return document


def initialize_fresh_opening_science(
    *, repo_root: Path, workspace_root: Path, source_commit: str, project_id: str = BSD.project_id,
    selection: Mapping[str, Any] | None = None,
) -> Mapping[str, Any]:
    """Commit the initial Context as the genesis principal or verify its prior commit."""
    loaded = load_canonical_snapshot(repo_root, project_id=project_id, source_commit=source_commit)
    if not loaded.ok or loaded.value is None:
        raise ValueError("unable to load the release target for scientific initialization")
    snapshot = loaded.value
    if snapshot.state["project"]["proof_status"] != "incomplete":
        raise ValueError("opening science requires an unresolved release target")
    mission_name = CHARTER_MISSIONS[project_id]
    document = bsd_opening_context(snapshot.state)
    paths = WorkspacePaths.from_root(workspace_root)
    store = WorkspaceStore.open(paths, expected_project_id=project_id,
                                expected_canonical_authority=snapshot.authority_vector.to_mapping())
    metadata = store.read_metadata()
    mission_id = TypedWorkspaceId(IdentityKind.MISSION, mission_name)
    initial = store.get_revision(RevisionRef(mission_id, 1))
    genesis_id = owner_genesis_command_id(source_commit, mission_name, selection)
    with store.snapshot_connection() as connection:
        origin = connection.execute("SELECT command_id FROM project_commit WHERE commit_no=1").fetchone()
    if initial is None or not origin or origin["command_id"] != genesis_id:
        raise WorkspaceIntegrityError("opening science requires the selected fresh Mission genesis")
    if selection is not None:
        policy = successor_mission_contract(project_id=project_id, execution_policy_selection=selection)["execution_policy"]
        if deep_thaw(initial.payload["execution_policy"]) != deep_thaw(policy):
            raise WorkspaceIntegrityError("opening science requires the original execution policy")
    if metadata["current_project_commit"] > 1:
        bound = store.get_revision(RevisionRef(mission_id, 2))
        context = store.get_revision(RevisionRef(TypedWorkspaceId(IdentityKind.CONTEXT, document["context_id"]), 1))
        if (bound is None or bound.payload.get("scientific_context_id") != document["context_id"]
            or context is None or deep_thaw(context.payload) != document):
            raise WorkspaceIntegrityError("an existing Mission cannot be adopted as the fresh scientific opening")
        return {"status": "verified", "mission_id": mission_name, "project_id": project_id,
                "context_id": document["context_id"], "project_commit": 2, "writes": False}
    if metadata["current_project_commit"] != 1 or initial.payload.get("scientific_context_id") is not None:
        raise WorkspaceIntegrityError("scientific initialization requires the unbound opening Mission")
    cut = {"project_commit": 1, **{key: metadata[key] for key in
            ("current_root_digest", "transition_head_digest", "canonical_authority_digest")}}
    if metadata["current_writer_epoch"] is not None:
        if metadata["current_writer_epoch"] != 1:
            raise WorkspaceIntegrityError("fresh scientific initialization can release only the original genesis writer")
        store.release_writer(store.reissue_writer_lease(attest_current_principal()), expected_project_commit=1,
                             expected_root_digest=cut["current_root_digest"],
                             expected_canonical_authority_digest=cut["canonical_authority_digest"])
    service = MissionInterface(store=store, cas=EvidenceCAS(paths), expected_mission_id=mission_name,
                               canonical_snapshot=snapshot)
    result = service.initialize_scientific_context_from_owner(
        expected_mission_revision=1, expected_mission_payload_sha256=initial.payload_digest,
        expected_canonical_authority_digest=cut["canonical_authority_digest"],
        expected_store_cut=cut, context_document=document,
    )
    return {"status": "initialized", "initialization": result}
