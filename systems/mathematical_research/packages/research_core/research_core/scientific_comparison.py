"""Optional comparisons over the shared scientific reader's authorized cut.

Only explicit typed links can establish common *references*. A text hit or
matching hypothesis is a lead. Determining which implications survive needs
a mathematical argument and the existing scientific writers.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping
import json
import re
from typing import Any

from .operation_timing import operation_timing_stage


_KINDS = ("branch", "candidate", "context", "evidence", "strategy")
_MAX_SELECTED = 12
_MAX_SUGGESTIONS = 25
_EXCERPT_CHARS = 256
_LINK_PREVIEW = 6
_SHARED_PREVIEW = 12


def comparison_selection_schema() -> dict[str, Any]:
    from .mission_operation_contract import (
        _array, _closed, _enum, _TEXT, _CANONICAL_CLAIM_HANDLE, _DISCOVERY_SELECTIONS,
    )

    record = {
        "type": "string",
        "pattern": (
            rf"^(?:(?:{'|'.join(_KINDS)}):[A-Za-z0-9][A-Za-z0-9._:-]{{0,191}}(?:@[1-9][0-9]*)?"
            rf"|{_CANONICAL_CLAIM_HANDLE}|canonical:obligations/obligation\.[A-Za-z0-9_.:-]{{1,154}}"
            r"(?:@(?:0|[1-9][0-9]*))?)(?![\s\S])"
        ),
    }
    # Use the same first-page contract as discover_batch. Per-reader
    # continuations deliberately belong to discover, never the compare page.
    batch = next(x["properties"] for x in _DISCOVERY_SELECTIONS
                 if x["properties"]["mode"]["const"] == "discover_batch")
    part = _closed({
        "id": {"type": "string", "pattern": (
            rf"^(?:{'|'.join(_KINDS)}):[A-Za-z0-9][A-Za-z0-9._:-]{{0,191}}@[1-9][0-9]*(?![\s\S])")},
        "treatment_id": _TEXT, "field": _TEXT,
        "index": {"type": "integer", "minimum": 0},
        "offset": {"type": "integer", "minimum": 0},
    }, required=("id",))
    part["oneOf"] = [{"required": ["field"]}, {"required": ["treatment_id"],
                      "not": {"anyOf": [{"required": ["index"]}, {"required": ["offset"]}]}}]
    return {
        **_closed({
            "mode": {"const": "compare"},
            "parts": {**_array(part, nonempty=True), "maxItems": _MAX_SELECTED,
                      "description": "Exact revision with treatment_id or a named excerpt field, optional zero-based list index and text offset. Can select several parts of one owner."},
            "queries": batch["queries"], "delivery": batch["delivery"],
            "purpose": _TEXT,
            "ids": {**_array(record, nonempty=True), "maxItems": _MAX_SELECTED,
                    "description": "Choose current or @revision handles. Selected records repeat on each query page."},
            "query": {**_TEXT, "description": "Optional clue for additional current project records."},
            "matching": {**_enum("literal", "text", "description", "combined"),
                         "description": "Literal owner substring by default. Other methods use internal Discovery."},
            "page_size": {"type": "integer", "minimum": 1, "maximum": _MAX_SUGGESTIONS,
                          "description": "Query hits before grouping. Defaults to three."},
            "cursor": _TEXT,
        }, required=("mode", "purpose")),
        "allOf": [
            {"anyOf": [{"required": [key]} for key in ("ids", "parts", "query", "queries")]},
            {"if": {"required": ["queries"]}, "then": {"not": {"required": ["query"]}}},
            {"if": {"required": ["delivery"]}, "then": {"required": ["queries"]}},
            {"if": {"anyOf": [{"required": [key]} for key in ("cursor", "matching", "page_size")]},
             "then": {"required": ["query"]}},
        ],
        "description": (
            "Compare named sources, find possible connections by query, or combine both. "
            "Use queries as in discover_batch for wider comparisons, including external work. "
            "Inspect full sources with each read selection. Suggestions and common references "
            "establish no shared premise, mathematical implication or authority."
        ),
    }


def excerpt_schema() -> dict[str, Any]:
    from .mission_operation_contract import _closed, _TEXT

    return _closed({"field": _TEXT, "text": _TEXT, "truncated": {"type": "boolean"}})


def source_checks_schema() -> dict[str, Any]:
    from .mission_operation_contract import _array, _closed, _nullable, _TEXT, _LINKED_CANDIDATES
    from .contribution_retrieval import link_schema

    count = {"type": "integer", "minimum": 0}
    return _closed({
        "examined": count, "remaining": count, "limits": _TEXT,
        "inspect_remaining": _array({"type": "object"}),
        "notices": _array(_closed({
            "cited_by": _array(_TEXT, nonempty=True), "cited": _TEXT, "current": _nullable(_TEXT),
            "reason": _TEXT, "excerpts": _array(excerpt_schema()), "inspect": {"type": "object"},
            "repairs": _LINKED_CANDIDATES, "uses": {"type": "object"},
            "recorded_links": _array(link_schema()), "link_count": count,
        }, required=("cited_by", "cited", "current", "reason", "excerpts", "inspect", "uses"))),
    })


def source_checks(service, reads, owners, *, cut: int):
    """Optional navigation beside ordinary participant reads. No write-time scan.

    Follow a small preview of distinct, typed references in the same authorized
    snapshot. Never infer a reference from prose, or disclose a stored payload
    that cannot be read through the ordinary reader.
    """
    from .contribution_retrieval import direct_links
    from .mission_retrieval import _ordinary_read_items, _ref_handle, working_record_navigation

    sources: dict[str, list[dict]] = {}
    relied = set()
    for record in reads:
        if record["status"] != "readable" or record["kind"] not in _KINDS:
            continue
        author = record["id"]
        for link in direct_links(service, record, cut=cut, owner=owners[author]):
            target = link["target_id"]
            if (link["relationship_kind"] != "revision_predecessor" and
                    target.partition(":")[0] in _KINDS and "@" in target):
                sources.setdefault(target, []).append(link)
                if link.get("treatment_id") and "reliance" in link["roles"]:
                    relied.add(target)
    checks = []
    cache = {}
    # Preserve the bounded read path. Give declared premises first look
    # even after a long bibliography. The exact outbound reader remains
    # available for every unexamined source, including historical mentions.
    ordered = sorted(sources, key=lambda target: target not in relied)
    selected = ordered[:8]
    for cited in selected:
        kind, identity, _ = service._parse_retrieval_id(cited)
        head = service._store.read_indexed_observation_reference(
            mission_id=service._mission_id, kind=kind, identity=identity, revision=None,
            source_project_commit=cut)
        current = _ref_handle(head[0]) if head is not None else None
        reason = None
        parts = []
        repairs = None
        if current is None:
            reason = "Current source unresolved at this cut."
        elif current != cited:
            reason = "Cited version has a different current head. Check what changed."
        if kind in {"branch", "candidate"}:
            # Quote the cited version. The comparison call below selects
            # both versions so a later finding stays distinct from this one.
            item, = _ordinary_read_items(service, [cited], cut=cut)
            if item["status"] != "readable":
                reason = "Cited source unresolved at this cut."
            else:
                document = json.loads(item["readable_content"])
                if kind == "branch" and document.get("scoped_failures"):
                    reason = "The cited Branch records a scoped failure. Check what survives."
                    fields = ("scoped_failures", "non_exclusions", "retained_residue", "revival_conditions")
                    parts = [x for x in excerpts(kind, document) if x["field"] in fields]
                if kind == "candidate":
                    nav = working_record_navigation(service, cited, cut=cut, cache=cache,
                                                    known_current=current == cited)
                    repairs = nav.get("linked_repair_candidates")
                    if repairs and reason is None:
                        reason = "Check linked repair Candidates and their scope before reusing this step."
                if kind == "candidate" and isinstance(document.get("standing"), Mapping) and (
                        document["standing"].get("status") == "withdrawn"):
                    reason = "The cited Candidate was withdrawn. Check the reason and any repair."
                    parts = [x for x in excerpts(kind, document) if x["field"] == "standing"]
        if reason:
            handles = [cited] + ([current] if current and current != cited else [])
            links = sorted(sources[cited], key=lambda edge: "reliance" not in edge["roles"])
            checks.append({"cited_by": list(dict.fromkeys(link["source_id"] for link in links)),
                           "recorded_links": links[:4], "link_count": len(links),
                           "cited": cited, "current": current,
                           "reason": reason, "excerpts": parts,
                           **({"repairs": repairs} if repairs else {}),
                           "uses": {"mode": "contributions", "id": cited, "direction": "incoming",
                                    "purpose": "Distinguish affected deductions from other recorded mentions."},
                           "inspect": {"mode": "compare", "ids": handles,
                                       "purpose": "Check the exact source, its scope and subsequent changes"}})
    if not checks and len(selected) == len(sources):
        return None
    remaining = dict.fromkeys(link["source_id"] for ref in ordered[len(selected):] for link in sources[ref])
    return {"examined": len(selected), "remaining": len(sources) - len(selected), "notices": checks,
            "inspect_remaining": [{"mode": "contributions", "id": owner, "direction": "outgoing",
                                   "purpose": "Check recorded roles, newer revisions and repairs beyond the preview."}
                                  for owner in remaining],
            "limits": "Direct references only, declared Context reliance first. Roles apply to the recorded step. "
                      "Inspect remaining links, objections and decisions to leave a route. Excerpts describe the cited revision. "
                      "A change need not invalidate an argument. Trace further links with contributions, "
                      "id and direction outgoing. Absence of a notice establishes no standing."}


def comparison_result_schema() -> dict[str, Any]:
    from .contribution_retrieval import link_schema
    from .mission_operation_contract import (
        _array, _closed, _enum, _nullable, _TEXT, _WORKING_RECORD_NAVIGATION,
    )

    origin = {"role": _enum("selected", "suggestion"), "requested_id": _TEXT}
    count = {"type": "integer", "minimum": 0}
    record = _closed({
        **origin, "status": {"const": "readable"}, "id": _TEXT, "kind": _TEXT,
        "excerpts": _array(excerpt_schema()), "read": {"type": "object"},
        "links": _array(link_schema()), "link_count": count,
        "match": {"type": "object"}, **_WORKING_RECORD_NAVIGATION,
        "current_excerpts": _array(excerpt_schema()),
        "part": {"type": "object"},
    }, required=(*origin, "status", "kind", "id", "excerpts", "read", "links", "link_count"))
    unavailable = _closed({**origin, "status": _enum("not_found", "unavailable"),
                           "reason": _TEXT, "correction": _TEXT})
    return _closed({
        "mode": {"const": "compare"}, "purpose": _TEXT, "project_commit_cut": count,
        "coverage": {"type": "object"}, "items": _array({"oneOf": [record, unavailable]}),
        "shared_references": _array(_closed({"target_id": _TEXT, "source_ids": _array(_TEXT, minimum=2)})),
        "shared_reference_count": count, "next_cursor": _nullable(_TEXT),
    })


# Projection priorities are display conveniences. Additional authored fields
# remain in the exact read, and names inside a treatment are never classified.
_FIELDS = {
    "candidate": (
        "standing", "exact_statement", "scope_and_reach", "domain", "hypotheses", "quantifiers",
        "normalization", "obligations", "gaps", "objections", "circularity_risks", "limitations",
        "non_inferences", "falsifiers", "discriminators", "mechanism", "claimed_scope",
        "normalizations", "smallest_falsifier", "lifecycle",
    ),
    # A formal Evidence subject can also hold thread and submission metadata.
    # Project the authored scientific fields only, even for a statement-free case.
    "evidence": (
        "subject.semantic_role", "subject.standing",
        "subject.statement", "subject.exact_statement", "subject.review_finding", "subject.disposition",
        "subject.hypotheses", "subject.domain", "subject.quantifiers", "subject.normalization",
        "exact_scope", "rigor", "limitations", "non_inferences", "subject.decision_consequence",
        "subject.non_exclusions", "subject.finding", "subject.source_comparisons", "canonical_item",
    ),
    "branch": (
        "question", "leverage_fingerprint", "scoped_failures", "non_exclusions", "retained_residue",
        "composition_interfaces", "recombination_interfaces", "revival_conditions", "nonclaims", "target_hook",
    ),
    "context": (
        "question", "purpose", "treatments", "known_omissions", "restrictions",
        "restricted_uses", "invalidation_conditions", "indispensable_ground",
    ),
    "strategy": (
        "integrated_comparison", "selected_bets", "serious_opportunities", "causal_inputs",
        "creativity_treatment", "attention_actions", "context_treatment", "reconsideration_conditions",
        "reversal_conditions", "revival_conditions",
    ),
}
_CANONICAL_FIELDS = (
    "temporal_status", "premise_conflicts", "document.exact_statement", "document.statement",
    "document.hypotheses", "document.limitations", "document.non_inferences", "review_limitations",
    "review_non_inferences", "decision_limitations", "decision_non_inferences",
    "proof_requirement_standing", "proof_requirement_scope", "change_basis", "document",
)


def _prefix_tokens(value: Any) -> Iterator[str]:
    """Render only tokens needed by a single preview, including very long nested strings."""
    if isinstance(value, Mapping):
        yield "{"
        for i, (key, child) in enumerate(value.items()):
            if i:
                yield ","
            yield from _prefix_tokens(key)
            yield ":"
            yield from _prefix_tokens(child)
        yield "}"
    elif isinstance(value, (list, tuple)):
        yield "["
        for i, child in enumerate(value):
            if i:
                yield ","
            yield from _prefix_tokens(child)
        yield "]"
    else:
        if isinstance(value, str):
            value = value[:_EXCERPT_CHARS + 1]
        yield json.dumps(value, ensure_ascii=False)


def _snippet(value: Any, query: str | None = None) -> tuple[str, bool]:
    """Clip the display only. Never allocate the full serialization of a nested field."""
    if isinstance(value, str):
        # The exact index preview is separate. Keep a nearby direct mention
        # when one occurs within the bounded opening of this field.
        start = 0
        if query and len(query) <= _EXCERPT_CHARS:
            match = re.search(re.escape(query), value[:4096], re.IGNORECASE)
            if match is not None:
                start = max(0, match.start() - min(64, _EXCERPT_CHARS - len(query)))
        return value[start:start + _EXCERPT_CHARS], start > 0 or len(value) > _EXCERPT_CHARS
    chunks = []
    left = _EXCERPT_CHARS
    for piece in _prefix_tokens(value):
        chunks.append(piece[:left])
        left -= len(piece)
        if left < 0:
            return "".join(chunks), True
    return "".join(chunks), False


def excerpts(kind: str, document: Mapping[str, Any], *, query: str | None = None) -> list[dict[str, Any]]:
    """Return literal, individually labelled previews of an ordinary reader projection."""
    result = []
    fields = _CANONICAL_FIELDS if kind.startswith("canonical_") else _FIELDS.get(kind, ())
    for field in fields:
        value: Any = document
        for key in field.split("."):
            value = value.get(key) if isinstance(value, Mapping) else None
        if value is None or value == "" or value == [] or value == {}:
            continue
        text, truncated = _snippet(value, query)
        result.append({"field": field, "text": text, "truncated": truncated})
    return result


def _suggestions(
    service: Any, query: Mapping[str, Any], *, cut: int, position: Any,
) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any], Any]:
    """Delegate matching, authority and continuations to the existing index owners."""
    from .mission_retrieval import _error, _indexed_search_page

    limit = query.get("page_size", 3)
    if limit > _MAX_SUGGESTIONS:
        _error("research_read_request_invalid", f"Compare page_size must be at most {_MAX_SUGGESTIONS}.")
    matching = query.get("matching", "literal")
    if matching == "literal":
        with operation_timing_stage("read_search"):
            page, after, _ = _indexed_search_page(service, {
                "kinds": _KINDS, "fields": ("content", "id", "title"),
                "query": query["query"], "page_size": limit,
            }, cut=cut, position=position)
        leads = [(item["id"], {
            "matching": matching, "fields": [m["field"] for m in item["match_provenance"]],
            "preview": _snippet(item["preview"], query["query"])[0],
        }) for item in page]
        return leads, {"matching": matching, "kinds": list(_KINDS), "revision_scope": "current_at_cut"}, after

    from .mission_discovery import retrieve

    with operation_timing_stage("read_discovery"):
        page, after = retrieve(service, {
            "mode": "discover", "purpose": query["purpose"], "query": query["query"],
            "matching": matching, "corpora": ["internal"], "revision_scope": "current",
            "page_size": limit,
        }, cut=cut, position=position)
    coverage = {field: page[field] for field in ("snapshot", "recipe_id", "state", "coverage", "candidate_scope")}
    leads = []
    for item in page["items"]:
        # Use only the qualified representative. The passage link preserves
        # original context, stored source status and navigation to corrections.
        if item["source"]["corpus"] != "internal":
            continue
        metadata = item["source"]["metadata"]
        handle = metadata["source_handle"]
        if metadata.get("canonical_record") and "qualified_item_read" in item:
            handle = item["qualified_item_read"]["ids"][0]
        if not handle.startswith(("canonical:claims/", "canonical:obligations/", *(kind + ":" for kind in _KINDS))):
            # No comparable semantic owner. Keep the authorized passage as
            # an explicit lead without adopting any statement from its bytes.
            handle = item["handle"]
        leads.append((handle, {
            "matching": matching, "passage_read": item["read"], "trust_class": item["trust_class"],
            "preview": _snippet(item.get("passage", {}).get("text", ""), query["query"])[0],
            "notice_count": len(item.get("known_notices", ())),
        }))
    return leads, {"matching": matching, "revision_scope": "current", "corpora": ["internal"],
                   "discovery": coverage}, after


def _part(service, part, *, cut, kind, document, purpose):
    """Only select from the ordinary scientific projection, never raw storage.

    A position in a list belongs to this revision only. In particular, do
    not apply it to the current revision to guess what changed.
    """
    from .mission_retrieval import _error, _research_selected_context

    def invalid(reason):
        _error("research_read_selection_invalid", reason)

    if "treatment_id" in part:
        if kind != "context":
            invalid("Select a treatment only on an exact scientific Context.")
        key = part["treatment_id"]
        selection = {"mode": "selected_context", "purpose": purpose, "id": part["id"],
                     "selection": {"mode": "treatments", "treatment_ids": [key]}}
        item, = _research_selected_context(service, selection, cut=cut)["items"]
        projection = json.loads(item["readable_content"])
        account = projection["treatments"][key]
        values = [(k, account[k]) for k in ("question", "account", "qualifications", "sources") if k in account]
        values.append(("context_qualifications", projection["context_qualifications"]))
        prefix = "/treatments/" + key.replace("~", "~0").replace("/", "~1")
    else:
        field = part["field"]
        if field not in _FIELDS.get(kind, ()) or field == "treatments":
            invalid("Use a labelled scientific excerpt field or a treatment_id for Context.")
        value = document
        for label in field.split("."):
            if not isinstance(value, Mapping) or label not in value:
                invalid("The selected field is absent from this exact scientific projection.")
            value = value[label]
        prefix = "/" + field.replace(".", "/")
        if "index" in part:
            ix = part["index"]
            if not isinstance(value, list) or ix >= len(value):
                invalid("The index must select an existing element of this exact list.")
            value = value[ix]
            prefix += "/" + str(ix)
        if "offset" in part:
            if not isinstance(value, str) or part["offset"] >= len(value):
                invalid("Offset must point inside the selected text.")
            value = value[part["offset"]:]
        selection = {"mode": "read", "purpose": purpose, "ids": [part["id"]]}
        values = [(field, value)]
    fragments = []
    for label, value in values:
        text, more = _snippet(value)
        fragments.append({"field": label, "text": text,
                          "truncated": bool(part.get("offset")) or more})
    return selection, fragments, prefix


def _card(
    service: Any, handle: str, *, role: str, query: Mapping[str, Any], cut: int,
    targets: dict[str, set[str]], cache: dict[Any, Any], part: Mapping | None = None,
) -> dict[str, Any]:
    """Load one record at a time. Never substitute the head for a historical input."""
    from .contribution_retrieval import direct_links
    from .mission_retrieval import _ordinary_read_items, _ref_handle, working_record_navigation

    origin = {"role": role, "requested_id": handle}
    owners: dict[str, Mapping[str, Any]] = {}
    item, = _ordinary_read_items(service, [handle], cut=cut, indexed_owners=owners)
    if item["status"] != "readable":
        return {**origin, **item}

    exact, kind = item["id"], item["kind"]
    document = json.loads(item["readable_content"])
    result = {
        **origin, "id": exact, "kind": kind, "status": "readable",
        "excerpts": excerpts(kind, document, query=query.get("query")),
        "read": {"mode": "read", "purpose": query["purpose"], "ids": [exact]},
    }
    links = []
    if kind in _KINDS:
        links = direct_links(service, item, cut=cut, owner=owners[exact])
        if part is not None:
            result["part"] = part
            result["read"], result["excerpts"], prefix = _part(
                service, part, cut=cut, kind=kind, document=document, purpose=query["purpose"])
            links = [edge for edge in links if edge["source_path"] == prefix
                     or edge["source_path"].startswith(prefix + "/")]
        for link in links:
            targets.setdefault(link["target_id"], set()).add(exact)
        if kind in ("evidence", "candidate"):
            result.update(working_record_navigation(service, exact, cut=cut, cache=cache))
        elif "@" in handle:
            _, identity, revision = service._parse_retrieval_id(exact)
            current = service._store.read_indexed_observation_reference(
                mission_id=service._mission_id, kind=kind, identity=identity, source_project_commit=cut,
            )
            if current is not None and current[0]["revision"] > revision:
                result["newer_revision"] = {"as_of_project_commit": cut, "handle": _ref_handle(current[0])}
        if "newer_revision" in result and part is None:
            current_item, = _ordinary_read_items(service, [result["newer_revision"]["handle"]], cut=cut)
            if current_item["status"] == "readable":
                result["current_excerpts"] = excerpts(kind, json.loads(current_item["readable_content"]))
    result.update(link_count=len(links), links=links[:_LINK_PREVIEW])
    return result


def compare(
    service: Any, query: Mapping[str, Any], *, cut: int, position: Any, sign=None,
) -> tuple[dict[str, Any], Any]:
    """Create one page. The shared reader binds the page to the current caller and cut."""
    targets: dict[str, set[str]] = {}
    cache: dict[Any, Any] = {}
    cards = [_card(service, handle, role="selected", query=query, cut=cut, targets=targets, cache=cache)
             for handle in query.get("ids", ())]
    cards.extend(_card(service, part["id"], role="selected", query=query, cut=cut,
                       targets=targets, cache=cache, part=part) for part in query.get("parts", ()))
    coverage: dict[str, Any] = {
        "basis": "named_revisions",
        "scope": (
            "Excerpts can omit fields and context. Follow each read and check changes before relying on a source. "
            "Shared references count only the direct links of selected and suggested scientific owners. "
            "They can include criticism or ancestry. Neither overlap nor a search match establishes a common "
            "obstacle. Disjoint references cannot exclude one."
        ),
        "question": (
            "Would a single argument settle both obligations under their actual hypotheses, "
            "or could an example separate them?"
        ),
    }
    after = None
    if "queries" in query:
        from .discovery_collections import explore
        request = {"mode": "discover_batch", "purpose": query["purpose"], "queries": query["queries"]}
        if "delivery" in query:
            request["delivery"] = query["delivery"]
        result = explore(service, request, cut=cut, sign=sign)
        coverage.update(basis="selected_and_discovery" if cards else "discovery",
                        discovery=result, comparison_scope=(
                            "Leads are separate from the selected arguments. Use the returned discover selections "
                            "for continuations. Check exact editions, hypotheses and failed transfers independently."))
    if "query" in query:
        leads, search, after = _suggestions(service, query, cut=cut, position=position)
        seen = {card.get("id", card["requested_id"]): card for card in cards if "part" not in card}
        for handle, match in leads:
            card = seen.get(handle)
            if card is None:
                if "passage_read" in match and handle == match["passage_read"]["handle"]:
                    card = {"role": "suggestion", "requested_id": handle, "id": handle,
                            "status": "readable", "kind": "discovery_passage", "excerpts": [],
                            "read": match["passage_read"], "links": [], "link_count": 0}
                else:
                    card = _card(service, handle, role="suggestion", query=query, cut=cut,
                                 targets=targets, cache=cache)
                cards.append(card)
                seen[handle] = card
            if card["status"] == "readable":
                card.setdefault("match", match)
        coverage.update(basis="selected_and_suggested" if query.get("ids") or query.get("parts") else "suggestions",
                        search=search, query=query["query"], hits=len(leads),
                        grouping="First hit per exact record on this page. Selected anchors repeat on later pages.")
    shared = []
    shared_count = 0
    for target, sources in targets.items():
        if len(sources) > 1:
            shared_count += 1
            if len(shared) < _SHARED_PREVIEW:
                shared.append({"target_id": target, "source_ids": sorted(sources)})
    return {
        "mode": "compare", "purpose": query["purpose"], "project_commit_cut": cut,
        "coverage": coverage, "items": cards, "next_cursor": None,
        "shared_references": shared, "shared_reference_count": shared_count,
    }, after
