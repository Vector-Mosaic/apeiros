"""Executive comparison of authored inquiries, alternatives and exposed treatment accounts.

This view never creates a relationship. The revision handles on both sides of
a link are responsible for its entire meaning. Unmatched accounts stay visible.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import Any, Mapping

from .executive_orientation import (
    current_strategy_in_snapshot,
    retrieval_handle,
    scientific_context_in_snapshot,
    semantic_owner_document,
)
from .json_support import canonical_json_bytes


def _excerpt(value: str, size: int = 320) -> str:
    return value if len(value) <= size else value[:size - 1] + "…"


def _selector(ref: Mapping[str, Any]) -> str:
    return f"{ref['id']}@{ref['revision']}"


def _selections(strategy: Mapping[str, Any]):
    # Stable zero-based positions in the displayed Strategy revision only.
    for i, bet in enumerate(strategy["selected_bets"]):
        yield {"kind": "selected_bet", "index": i, "bet": _excerpt(bet["bet"]),
               "discriminator": _excerpt(bet.get("discriminator") or ""),
               "owner_refs": [_selector(ref) for ref in bet["owner_refs"]]}
    for i, item in enumerate(strategy["serious_opportunities"]):
        yield {"kind": "opportunity", "index": i, "relationship": item["relationship"],
               "opportunity_cost": _excerpt(item["qualitative_opportunity_cost"]),
               "owner_refs": [_selector(item["opportunity_ref"])]}
    for i, item in enumerate(strategy["causal_inputs"]):
        yield {"kind": "causal_input", "index": i,
               "decision_consequence": _excerpt(item["decision_consequence"]),
               "owner_refs": [_selector(item["source_ref"])]}
    for i, item in enumerate(strategy["creativity_treatment"]):
        yield {"kind": "creativity_treatment", "index": i, "treatment": _excerpt(item["treatment"]),
               "decision_consequence": _excerpt(item["decision_consequence"]),
               "owner_refs": [_selector(ref) for ref in item["owner_refs"]]}
    for i, item in enumerate(strategy["attention_actions"]):
        yield {"kind": "branch_attention", "index": i, "attention": item["attention"],
               "consequence": _excerpt(item["consequence"]), "owner_refs": [_selector(item["branch_ref"])]}
    for i, item in enumerate(strategy["context_treatment"]):
        yield {"kind": "context_treatment", "index": i, "treatment": _excerpt(item["treatment"]),
               "owner_refs": [_selector(item["context_ref"])]}
    for field in ("reconsideration_conditions", "reversal_conditions", "revival_conditions"):
        for i, item in enumerate(strategy[field]):
            yield {"kind": field, "index": i, "condition": _excerpt(item["condition"]),
                   "owner_refs": [_selector(ref) for ref in item["owner_refs"]]}


def _accounts(science: Mapping[str, Any]):
    notices = defaultdict(list)
    for change in science["source_changes"]:
        ref = change["current_reference"]
        for use in change["affected"]:
            key = (retrieval_handle(use["context_reference"]), use["treatment_id"])
            notices[key].append({"cited": retrieval_handle(change["cited_reference"]),
                                 "state": change["state"],
                                 "current": None if ref is None else retrieval_handle(ref)})
    for i, entry in enumerate(science["treatments"]):
        context = retrieval_handle(entry["context_reference"])
        tid = entry["treatment_id"]
        account = entry["content"]
        refs = [context]
        for source in account["sources"]:
            if {"recognition", "reliance"}.intersection(source["roles"]):
                refs.append(retrieval_handle(source["reference"]))
        changes = notices[context, tid]
        yield {"kind": "treatment", "index": i, "context": context, "treatment_id": tid,
               "question": _excerpt(account["question"]), "account": _excerpt(account["account"]),
               "qualifications": [_excerpt(x) for x in account["qualifications"][:3]],
               "qualification_count": len(account["qualifications"]),
               "source_change_count": len(changes), "source_changes": changes[:3],
               "owner_refs": list(dict.fromkeys(refs))}


def _connect(records, start, size):
    # Group authored references once. Two accounts in the same Context alone
    # must never imply a link.
    positions = defaultdict(list)
    citations = defaultdict(list)
    for pos, item in enumerate(records):
        for identity in item["owner_refs"]:
            positions[identity].append(pos)
            if item.get("context") != identity:
                citations[identity].append(pos)
    page = []
    for pos in range(start, min(start + size, len(records))):
        item = records[pos]
        visible = item["owner_refs"][:8]
        row = {**item, "owner_refs": visible, "reference_count": len(item["owner_refs"])}
        matches = []
        for ref in visible:
            # Avoid walking every sibling treatment for a common container.
            index = citations if item.get("context") == ref else positions
            for j in index[ref]:
                other = records[j]
                if j == pos:
                    continue
                matches.append({"kind": other["kind"], "index": other["index"], "via": ref})
                if len(matches) >= 6:
                    break
            if len(matches) >= 6:
                break
        row["connections"] = matches
        row["connections_may_omit_matches"] = len(matches) == 6 or len(visible) < row["reference_count"]
        comparable = [r for r in visible if r.startswith(("branch:", "candidate:", "evidence:", "strategy:", "context:"))]
        if comparable:
            row["compare"] = {"mode": "retrieve", "selection": {
                "mode": "compare", "ids": comparable,
                "purpose": "Compare these particular records, their premises, limits and corrections"}}
        page.append(row)
    return page


def decision_page_in_snapshot(service, *, after, page_size):
    """Use orient's scientific readers without the proof and organization inventory."""
    mission_ref, _ = service._resolve_owner_selector({"id": f"mission:{service._mission_id}"})
    mission = service._read_recovery_owner_revision(
        kind="mission", identity=service._mission_id, revision=mission_ref["revision"])
    strategy = current_strategy_in_snapshot(service, mission)
    handle = retrieval_handle(strategy.to_reference())
    position = semantic_owner_document("strategy", strategy.record.document)
    science = scientific_context_in_snapshot(service, mission)
    records = [*_selections(position), *_accounts(science)]
    # Unrelated worker activity must not invalidate paging. A changed mathematical
    # basis must not silently reassign an old offset to a different proposal.
    basis = hashlib.sha256(canonical_json_bytes([
        handle, science["root_reference"],
        [[x["context_reference"], x["treatment_id"]] for x in science["treatments"]],
        [[x["state"], x["cited_reference"], x["current_reference"]] for x in science["source_changes"]],
        science["unavailable"],
    ])).hexdigest()
    start = 0
    if after is not None:
        if after[0] != basis:
            raise ValueError("Current Strategy or scientific Context changed. Restart research_decisions without after.")
        offset = after[1]
        if not (len(offset) <= 18 and offset.isascii() and offset.isdecimal()
                and 0 < int(offset) < len(records) and str(int(offset)) == offset):
            raise ValueError("Copy next_after from the prior research_decisions page.")
        start = int(offset)
    page = _connect(records, start, page_size)
    end = start + len(page)
    return {
        "mission_id": service._mission_id, "project_commit_cut": service._store.read_metadata()["current_project_commit"],
        "base_strategy": handle, "integrated_comparison": _excerpt(position["integrated_comparison"], 560),
        "scientific_context_state": science["state"], "unavailable_count": len(science["unavailable"]),
        "state": "present" if page else "none", "records": page, "record_count": len(records),
        "next_after": [basis, str(end)] if end < len(records) else None,
        "limits": "Excerpts of Strategy and exposed scientific Context only. Indices are zero-based within each "
                  "kind at this basis. Connections preview exact shared revisions, including Context, recognition "
                  "or reliance. They establish neither agreement nor assignment. Read full accounts, restrictions, "
                  "omissions and source changes in orient before deciding. Use the shared reader for other proposals, "
                  "Evidence, scoped failures and contributor history. An absent link leaves relevance open.",
        "orientation": {"operation": "orient", "input": {}},
        "staffing": {"operation": "list", "input": {"kind": "research_coverage"}},
    }
