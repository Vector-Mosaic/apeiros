"""Exact references relevant to a change in the scientific record.

Resolve both directions with the same indexed owner reader. The source_id
is always the citing revision. Its relation to the target_id is local to
one source_path, even when the two records occur together many times.
"""
from __future__ import annotations

import json
import re

from .contribution_retrieval import contributions
from .research_decisions import _PURPOSE, _digest, _focus_call


def focus_call(source, direction="incoming"):
    return _focus_call("connections", source=source, direction=direction)


def is_repair(link):
    """A synthesis author's free-text role named repair_of is not a Candidate repair."""
    return (link["relationship_kind"] == "candidate_genealogy"
            and link["source_id"].startswith("candidate:")
            and re.fullmatch(r"/genealogy/[0-9]+/candidate_ref", link["source_path"]) is not None
            and tuple(link["roles"]) == ("repair_of",))


def is_objection(record):
    """An objection *in this record*, not a verdict about each thing it cites."""
    return record["kind"] == "evidence" and (
        record.get("semantic_role") == "objection" or record.get("rigor") == "objection"
        or record.get("standing") in ("material_objection", "reject", "invalidated")
    )


def _interpret(link, citing):
    if link["relationship_kind"] == "revision_predecessor":
        return "previous_revision"
    if link["relationship_kind"] == "capture_artifact":
        return "recorded_capture_scope"
    if link.get("treatment_id"):
        return "declared_reliance" if "reliance" in link["roles"] else "recognition_or_history"
    if is_repair(link):
        return "repair"
    if link["relationship_kind"] in ("candidate_genealogy", "branch_genealogy"):
        return "ancestry"
    if link["source_path"].startswith("/subject/answers_closed_finding/"):
        return "answer_to_finding"
    if is_objection(citing):
        return "objection_record"
    if citing["kind"] == "candidate" and link["source_path"].startswith(("/supporting_refs/", "/argument_edges/")):
        return "candidate_support"
    if citing["kind"] == "evidence" and re.fullmatch(
            r"/subject/dependencies/[0-9]+/input_roles/[0-9]+/reference", link["source_path"]):
        return "synthesis_input"
    return "citation"


def describe(record, *, citing=None):
    """Give each primitive link its own reading. No scan, current-head substitution or text scoring."""
    owner = record if citing is None else citing
    return [{**link, "interpretation": _interpret(link, owner)} for link in record["links"]
            if link["source_id"] == owner["id"]]


def _compare(anchor, neighbor, links):
    from .scientific_comparison import _MAX_SELECTED

    # Include the exact records even on a withdrawal, head change or repair.
    # Focus on specific treatments when known. Do not carry a source's
    # treatment ids over to its successor, which can have a different scope.
    ids = dict.fromkeys(r["id"] for r in (anchor, neighbor))
    parts = {}
    for link in links:
        if link.get("treatment_id"):
            parts[link["source_id"], link["treatment_id"]] = None
        selection = link.get("selection", {})
        if selection.get("mode") == "treatments":
            for key in selection["treatment_ids"]:
                parts[link["target_id"], key] = None
    for r in (anchor, neighbor):
        if r.get("current_id"):
            ids[r["current_id"]] = None
    selection = {"mode": "compare", "purpose": _PURPOSE, "ids": list(ids)}
    if parts and len(parts) <= _MAX_SELECTED:
        selection["parts"] = [{"id": handle, "treatment_id": name} for handle, name in parts]
    return {"mode": "retrieve", "selection": selection}


def page(service, source, *, direction, cut, size, position):
    """Return a held-cut anchor and its neighbors. Incoming and outgoing use identical edge meanings."""
    query = {"id": source, "purpose": _PURPOSE, "direction": direction, "page_size": min(size, 100)}
    selection, more = contributions(service, query, cut=cut, position=position)
    anchor, records = selection["anchor"], selection["items"]
    for record in records:
        citing = record if direction == "incoming" else anchor
        links = describe(record, citing=citing)
        record["connections"] = links
        record["compare"] = _compare(anchor, record, links)
    return anchor, records, selection["omissions"], more


def _cursor(common, authority, value):
    # This is an organization list keyset, never an authorization or a
    # portable reader grant. The enclosing list call revalidates active
    # authority at every request. Bind the exact execution and direction.
    return [_digest([common["mission_id"], dict(authority.binding), common["focus"], value]), value]


def validate_incoming(position: str, prior: int) -> None:
    """Accept the exact indexed reader keyset. The reader also checks the actual projection binding."""
    decoded = json.loads(position)
    if not isinstance(decoded, dict) or set(decoded) != {"owner_content_after", "index_binding"}:
        raise ValueError()
    index = decoded["index_binding"]
    if (not isinstance(index, dict) or set(index) != {"source_project_commit", "projection_profile_digest"}
            or type(index["source_project_commit"]) is not int or index["source_project_commit"] != prior):
        raise ValueError()
    key = decoded["owner_content_after"]
    if (not isinstance(key, list) or len(key) != 3
            or key[0] not in ("branch", "candidate", "context", "evidence", "strategy")
            or not isinstance(key[1], str) or not key[1] or type(key[2]) is not int or key[2] < 1):
        raise ValueError()


def _position(common, authority, after):
    cut = common["project_commit_cut"]
    if after is None:
        return cut, None
    try:
        if after != _cursor(common, authority, after[1]):
            raise ValueError()
        row = json.loads(after[1])
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError()
        prior, position = row
        if type(prior) is not int or not 0 <= prior <= cut or not isinstance(position, str):
            raise ValueError()
        if common["focus"].get("direction", "incoming") == "outgoing":
            from .research_decisions import _focus
            _focus({"view": "connections", "source": position})
        else:
            validate_incoming(position, prior)
        return prior, position
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Copy next_after from this participant's original connections selection.") from exc


def _people(record):
    return set(record.get("candidate_contributors", ())) | ({record["contributor"]} if record["contributor"] else set())


def decision_page(service, common, *, authority, after, page_size):
    focus = common["focus"]
    direction = focus.get("direction", "incoming")
    cut, position = _position(common, authority, after)
    anchor, records, omissions, more = page(
        service, focus["source"], direction=direction, cut=cut, size=page_size, position=position)
    if anchor:
        named = _people(anchor)
        for record in (anchor, *records):
            # Incoming links in the general reader already offer this
            # executive action. Do not suggest it to a researcher.
            if record.get("contributor") and authority.role in {"role1", "executive"}:
                record["check_holder"] = _focus_call("coverage", contributor=record["contributor"])
            else:
                record.pop("check_holder", None)
            if record is not anchor:
                # Suppress duplicate display, preserving the role, path and scope.
                record.pop("links")
                record["shared_participants"] = sorted(named & _people(record))
            record["read"] = {"mode": "retrieve", "selection": record["read"]}
            record["incoming"] = focus_call(record["id"])
            record["outgoing"] = focus_call(record["id"], "outgoing")
    return {
        **common, "project_commit_cut": cut, "direction": direction, "anchor": anchor,
        "state": "present" if records else "none", "records": records, "omissions": omissions,
        "next_after": _cursor(common, authority, json.dumps([cut, more])) if more is not None else None,
        "limits": "Each source_id cites the exact target_id. Only a declared treatment reliance says that "
                  "judgment needs the step. Check the precise use of Candidate support and synthesis inputs. "
                  "An objection may concern only part of the argument or a different citation. A repair is a "
                  "proposal. Compare the original, current standing and surviving cases before relying. "
                  "Known submitters can preserve others' work. Absence of visible overlap leaves independence open. "
                  "Open exact records for omitted links and follow next_after even after empty pages. "
                  "New lookups use the current cut. These records grant no admission or staffing authority.",
    }
