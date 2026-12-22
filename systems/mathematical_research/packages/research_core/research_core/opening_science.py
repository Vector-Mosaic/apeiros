"""Install the initial independent scientific Context before the first Mission Host starts."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .canonical_snapshot import load_canonical_snapshot
from .context_revision import _validate_first_class_context_document
from .evidence_store import EvidenceCAS
from .mission_interface import MissionInterface
from .mission_owner import owner_genesis_command_id, successor_mission_contract
from .mission_preparation import CHARTER_MISSIONS
from .research_model import deep_thaw
from .scientific_target import BSD, COLLATZ, for_project
from .workspace_paths import WorkspacePaths, attest_current_principal
from .workspace_schema import IdentityKind, RevisionRef, TypedWorkspaceId
from .workspace_store import WorkspaceIntegrityError, WorkspaceStore


def _opening_context(state: Mapping[str, Any]) -> dict[str, Any]:
    """Construct the exact, replayable opening for the selected charter."""
    subject = for_project(state["project"]["id"])
    target = state["target"]
    source = next(item for item in state["sources"] if item["id"] == target["source_ref"])
    purpose = successor_mission_contract(project_id=subject.project_id)["purpose"]
    criterion = {
        "question": f"What establishes a proof or disproof of the {subject.title}?",
        "account": f"{purpose['proof_standard']} "
                   f"Read canonical:claims/{target['id']}@0 for the exact target and the Mission's proof standard. "
                   f"{source['author']}, {source['title']}, {source['locator']}: {source['url']}.",
        "qualifications": [target["related_refinement"]], "sources": [],
    }
    document = {
        "schema_version": 3, "kind": "first_class_context",
        "project_id": subject.project_id, "mission_id": CHARTER_MISSIONS[subject.project_id],
        "context_id": f"context.{subject.short_name.lower()}.scientific",
        "purpose": "Preserve mathematical results, their scope, and the questions they leave open across changes in Strategy.",
        "exposed_treatments": [],
        "restrictions": [],
        "independence_treatment": {"method": "Preserve hypotheses, normalization, independent checks and unresolved implications."},
    }
    if subject == BSD:
        document["question"] = BSD.statement + " Can this equality be proved for all such curves, or can its universal claim be refuted?"
        document["treatments"] = {
            "rank-conjecture": {**criterion, "question": "What establishes a proof or disproof of rank BSD?"},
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
        }
        document["known_omissions"] = ["No argument for all higher-rank curves or rigorously verified counterexample has been supplied."]
        document["restricted_uses"] = ["A finite collection of agreeing curves establishes the rank equality for a larger family only with a proved reduction."]
    elif subject == COLLATZ:
        document["question"] = COLLATZ.statement + " Can this be proved, or can a positive orbit avoid 1 forever?"
        document["treatments"] = {
            "collatz-conjecture": criterion,
            "least-exception": {
                "question": "Which conditions must hold along a single exceptional positive orbit?",
                "account": (
                    "Suppose m is the least positive start that never reaches 1. Every iterate is also an "
                    "exception, hence at least m. In particular m is odd. A repeated value gives a cycle "
                    "avoiding 1. With no repeat, each finite interval contains only finitely many iterates, "
                    "so the orbit tends to infinity. Conversely, proving a strict drop below each start "
                    "greater than 1 rules out a least exception and proves the conjecture."
                ),
                "qualifications": [
                    "A different start realizing each finite segment need not yield a positive start for the infinite orbit.",
                    "This is one possible opening. Role1 may choose any route."
                ],
                "sources": [],
            },
            "predecessors": {
                "question": "Would even one exception force too many failures of convergence?",
                "account": (
                    "Any exception has a forward iterate a coprime to 3. Divide to an odd value then apply "
                    "the odd step. Every positive predecessor reaching a must avoid 1 because the orbit "
                    "of 1 is periodic. Thus a positive lower natural density of predecessors for each such "
                    "fixed a, together with upper natural density one of starts reaching 1, would preclude "
                    "any exception. The lower bound may depend on a."
                ),
                "qualifications": [
                    "This is a conditional reduction. Check both hypotheses for the actual map and counting convention.",
                    "Reaching a growing threshold does not by itself establish reaching 1."
                ],
                "sources": [],
            },
        }
        document["known_omissions"] = ["The opening supplies neither universal convergence nor a proof of an exceptional start."]
        document["restricted_uses"] = ["An exhaustive finite calculation settles the conjecture only if its coverage suffices by proof."]
    else:
        raise ValueError("this project has no fresh scientific opening")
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
    document = _opening_context(snapshot.state)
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
