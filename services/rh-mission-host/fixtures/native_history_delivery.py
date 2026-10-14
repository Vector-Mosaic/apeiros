"""Seed disposable scientific text for the native/code-mode delivery check.

The literal qualifications are the oracle. Retrieval never supplies the expected
answer. This synthetic history makes no claim about mathematical correctness.
Run only through the credentialless staging fixture; no production input exists.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import traceback


_PHASE = "seed_import"
_ERROR_CATEGORIES = frozenset({
    "AssertionError", "TypeError", "ValueError", "KeyError", "AttributeError",
    "ImportError", "ModuleNotFoundError", "FileNotFoundError", "PermissionError",
    "OSError", "RuntimeError", "MissionInterfaceError", "WorkspaceStoreError",
    "WorkspaceIntegrityError",
})


def main() -> None:
    global _PHASE
    repo, workspace = Path(sys.argv[1]), Path(sys.argv[2])
    project_id, mission_id, release_sha = sys.argv[3:6]
    research = repo / "packages/research-core"
    sys.path[:0] = [str(research), str(research / "tests"),
                   str(repo / "packages/research-attempt-adapter")]
    from research_core.canonical_snapshot import load_canonical_snapshot
    from research_core.mission_interface import MissionInterface
    from research_core.mission_operation_contract import project_mission_host_model_projection
    from research_core.research_model import deep_thaw
    from test_mission_interface_direct import _direct_genesis_fixture

    _PHASE = "seed_snapshot"
    loaded = load_canonical_snapshot(repo, source_commit=release_sha)
    assert loaded.ok and loaded.value is not None, loaded.failure
    _PHASE = "seed_initialize"
    interface = MissionInterface.initialize_from_owner(
        workspace, project_id=project_id, mission_id=mission_id,
        canonical_snapshot=loaded.value,
        genesis_seed=_direct_genesis_fixture(project_id=project_id, mission_id=mission_id),
        owner_command_id="native-history-delivery.bootstrap",
    )
    # The normal Host opens the next epoch. The seed uses ordinary owner writes,
    # then a real checkpoint; no raw SQLite rows or mocked research reader.
    _PHASE = "seed_authorize"
    epoch = interface.authorize_executive_epoch_from_owner({
        "expected_cut": deep_thaw(interface.host_snapshot()["authorization_cut"]),
    })["executive_epoch_id"]
    _PHASE = "seed_bind"
    seed_goal = workspace.parent / "seed-goal"
    seed_goal.mkdir()
    interface.bind_executive_epoch_from_owner({
        "executiveEpochId": epoch, "rootThreadId": "thread.native-history-seed",
        "workspaceRoot": str(seed_goal),
    })

    qualifications = [
        "QUALIFICATION_BEGIN: ∀ q∈(0,1/7), this estimate is conditional on uniform remainder control.",
        "QUALIFICATION_MIDDLE: Failure of the cubic bound does not refute the route; no q=1/6 conclusion follows.",
        "QUALIFICATION_END: A saved proposal is not accepted mathematics; normalization A2 remains excluded.",
    ]
    paragraph = "Retained illustrative argument: separate the benchmark identity from the actual residual estimate.\n"
    cases = []
    for name, repeats in (("inline", 32), ("paged", 3100)):
        statement = "\n".join((qualifications[0], paragraph * repeats,
                               qualifications[1], paragraph * repeats, qualifications[2]))
        identity = f"candidate:native-history-{name}"
        def save(exact_statement: str, *, later_qualification: bool = False):
            result = interface.execute_semantic_operation({
                "schema_version": "mathematical_research.mission_semantic_request.v1",
                "operation": "record_candidate", "input": {
                    "candidate_id": identity, "proposal_kind": "lemma",
                    "exact_statement": exact_statement,
                    "standing": {"status": "open", "basis": "Synthetic delivery fixture; no accepted result."},
                    "limitations": ["Uniform remainder control remains unproved."] + (
                        ["Revision 2 adds a separate synthetic qualification absent from revision 1."]
                        if later_qualification else []
                    ),
                    "non_inferences": ["This is not an RH proof or a validated worker conclusion."],
                },
            }, executive_epoch_id=epoch)
            assert result["status"] == "completed", result
            return result["result"]
        _PHASE = f"seed_{name}_first"
        saved = save(statement)
        assert saved["revision"] == 1, saved
        # The statement defines Candidate identity and cannot be rewritten under
        # that same identity. Evolve its qualifications instead; selecting @1
        # must still return the original limitations, not this later head.
        _PHASE = f"seed_{name}_head"
        updated = save(statement, later_qualification=True)
        assert updated["revision"] == 2, updated
        cases.append({"name": name, "handle": identity + "@1",
                      "statement": statement, "qualifications": qualifications,
                      "statement_characters": len(statement),
                      "standing_status": "open",
                      "limitations": ["Uniform remainder control remains unproved."],
                      "non_inferences": ["This is not an RH proof or a validated worker conclusion."]})
    _PHASE = "seed_checkpoint"
    checkpoint = interface.execute_semantic_operation({
        "schema_version": "mathematical_research.mission_semantic_request.v1",
        "operation": "checkpoint", "input": {},
    }, executive_epoch_id=epoch)
    assert checkpoint["status"] == "completed", checkpoint
    _PHASE = "seed_projection"
    print(json.dumps({"cases": cases,
                      "projection": deep_thaw(project_mission_host_model_projection())}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Keep a genuine source frame and closed category, never an assertion's
        # scientific payload, environment value or arbitrary exception message.
        source = None
        repo = Path(sys.argv[1]).resolve()
        for frame in reversed(traceback.extract_tb(error.__traceback__)):
            candidate = Path(frame.filename).resolve()
            if candidate.is_relative_to(repo) and candidate.is_file() and candidate.suffix == ".py":
                source = {"file": candidate.relative_to(repo).as_posix(), "line": frame.lineno}
                break
        category = type(error).__name__
        print(json.dumps({"phase": _PHASE,
                          "category": category if category in _ERROR_CATEGORIES else "OtherError",
                          "source": source}), file=sys.stderr)
        raise SystemExit(1)
