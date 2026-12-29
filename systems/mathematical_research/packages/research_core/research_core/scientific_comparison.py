"""Optional comparisons over the shared scientific reader's authorized cut.

Only explicit typed links can establish common *references*. A text hit or
matching hypothesis is a lead. Determining which implications survive needs
a mathematical argument and the existing scientific writers.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from itertools import islice, zip_longest
import json
import re
from typing import Any

from .comparison_evidence import SOURCE_COMPARISON_FIELDS
from .operation_timing import operation_timing_stage


_KINDS = ("branch", "candidate", "context", "evidence", "strategy")
_MAX_SELECTED = 12
_MAX_SUGGESTIONS = 25
_EXCERPT_CHARS = 256
_LINK_PREVIEW = 6
_SHARED_PREVIEW = 12
_SOURCE_PREVIEW = 8
_STEP_PREVIEW = 4
_COMPARISON_PATH = "subject.source_comparisons."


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
                      "description": "Exact revision with treatment_id or a named excerpt field, optional zero-based list index and text offset. Select one authored aspect with field subject.source_comparisons.<aspect> and index. Copy next_offset into offset for more."},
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

    return _closed({"field": _TEXT, "text": _TEXT, "truncated": {"type": "boolean"},
                    "next_offset": {"type": "integer", "minimum": 1}},
                   required=("field", "text", "truncated"))


def source_checks_schema() -> dict[str, Any]:
    from .mission_operation_contract import _array, _closed, _enum, _nullable, _TEXT, _LINKED_CANDIDATES
    from .contribution_retrieval import link_schema

    count = {"type": "integer", "minimum": 0}
    step = _closed({"id": _TEXT, "path": _TEXT, "roles": _array(_TEXT), "treatment_id": _TEXT,
                    "excerpts": _array(excerpt_schema())}, required=("id", "path", "roles"))
    return _closed({
        "examined": count, "remaining": count, "limits": _TEXT,
        "inspect_remaining": _array({"type": "object"}),
        "authorship": _array(_closed({
            "id": _TEXT, "origin_project_commit": count, "submitted_by": _nullable(_TEXT),
            "candidate_contributors": _array(_TEXT), "candidate_origin": _TEXT,
            "reader_overlap": _enum("submitter", "candidate_contributor", "unconfirmed"),
        }, required=("id", "origin_project_commit", "submitted_by", "reader_overlap"))),
        "authorship_remaining": count,
        "shared_participants": _array(_closed({"participant_id": _TEXT, "ids": _array(_TEXT, minimum=2)})),
        "helper_material": _array(_closed({
            "sources": _array(_closed({"id": _TEXT, "artifact": _TEXT}), nonempty=True),
            "shared_between_records": {"type": "boolean"}, "inspect": {"type": "object"},
        })),
        "capture_sources_examined": count, "capture_sources_remaining": count,
        "challenges": _array(_closed({
            "cited": _TEXT, "current": _nullable(_TEXT), "signals": _array(_TEXT, nonempty=True),
            "steps": _array(step, nonempty=True), "link_count": count,
            "inspect": {"type": "object"}, "uses": {"type": "object"},
        })),
        "notices": _array(_closed({
            "cited_by": _array(_TEXT, nonempty=True), "cited": _TEXT, "current": _nullable(_TEXT),
            "reason": _TEXT, "excerpts": _array(excerpt_schema()), "inspect": {"type": "object"},
            "repairs": _LINKED_CANDIDATES, "uses": {"type": "object"},
            "recorded_links": _array(link_schema()), "link_count": count,
        }, required=("cited_by", "cited", "current", "reason", "excerpts", "inspect", "uses"))),
    })


def _relied(link):
    return bool(link.get("treatment_id") and "reliance" in link["roles"])


def _support(link):
    # Field names alone do not establish reliance. In particular, recognition
    # and history remain distinct even when they point to the very same source.
    return link["source_path"].startswith((
        "/supporting_refs/", "/argument_edges/", "/causal_inputs/",
        "/subject/interpreted_owner_inputs/", "/subject/cited_basis/",
    ))


def _step(link):
    summary = {"id": link["source_id"], "path": link["source_path"], "roles": link["roles"]}
    if "treatment_id" in link:
        summary["treatment_id"] = link["treatment_id"]
    values = {"why": link.get("why"), **link.get("dependency", {})}
    fragments = []
    for field in ("dependent_judgment", "change_that_matters", "why"):
        if values.get(field):
            text, more = _snippet(values[field])
            fragments.append({"field": field, "text": text, "truncated": more})
    if fragments:
        summary["excerpts"] = fragments
    return summary


def _challenge(cited, current, links, signals, uses):
    """Select exact local deductions and the step they cite, never a guessed new part."""
    preview = links[:_STEP_PREVIEW]
    ids = {}
    parts = {}
    for link in preview:
        source = link["source_id"]
        if "treatment_id" in link:
            parts[source, link["treatment_id"]] = None
        else:
            ids[source] = None
        selection = link.get("selection", {})
        if cited.startswith("context:") and selection.get("mode") == "treatments":
            for treatment in selection["treatment_ids"]:
                parts[cited, treatment] = None
        else:
            ids[cited] = None
    if len(parts) > _MAX_SELECTED:
        # Stay within one valid comparison. The whole cited revision retains
        # the full source selection even if it names many treatments.
        parts = {part: None for part in parts if part[0] != cited}
        ids[cited] = None
    if current and current != cited:
        ids[current] = None
    inspect = {"mode": "compare", "purpose": "Test the exact cited implication under each step’s hypotheses."}
    if ids:
        inspect["ids"] = list(ids)
    if parts:
        inspect["parts"] = [{"id": owner, "treatment_id": key} for owner, key in parts]
    return {"cited": cited, "current": current, "signals": signals,
            "steps": [_step(link) for link in preview], "link_count": len(links),
            "inspect": inspect, "uses": uses}


def _issue(kind, document):
    if kind == "branch" and document.get("scoped_failures"):
        fields = ("scoped_failures", "non_exclusions", "retained_residue", "revival_conditions")
        return ("The cited Branch records a scoped failure. Check what survives.",
                [x for x in excerpts(kind, document) if x["field"] in fields])
    if kind == "candidate" and isinstance(document.get("standing"), Mapping):
        message = {
            "withdrawn": "The cited Candidate was withdrawn. Check the reason and any repair.",
            "failed": "The cited Candidate records failure. Check which step failed.",
            "refuted_at_scope": "The cited Candidate records a refutation. Check its exact scope.",
        }.get(document["standing"].get("status"))
        if message:
            return message, excerpts(kind, {"standing": document["standing"]})
    return None


def _current(service, exact, *, cut, cache):
    """Resolve each head once by reference, even when several parts share it."""
    from .mission_retrieval import _ref_handle

    kind, identity, _ = service._parse_retrieval_id(exact)
    key = ("comparison_head", cut, kind, identity)
    if key not in cache:
        head = service._store.read_indexed_observation_reference(
            mission_id=service._mission_id, kind=kind, identity=identity, revision=None,
            source_project_commit=cut)
        cache[key] = _ref_handle(head[0]) if head is not None else None
    return cache[key]


class _SourceChecks:
    """One-hop navigation for named, ordinary scientific inputs in one held cut.

    Keep compact facts, never an entire requested bibliography of source
    documents. The shared link reader authenticates each input. For a new
    citation require its own readable projection before attributing anything.
    """

    def __init__(self, service, cut, reader, cache):
        self.service = service
        self.cut = cut
        self.reader = reader
        self.cache = cache
        self.sources = {}
        self.named = set()
        self.unavailable = set()
        self.issues = {}
        self.authorship = {}
        self.submissions = {}
        self.captures = {}

    def _attribute(self, exact, owner):
        from .contribution_retrieval import candidate_attribution

        if exact in self.authorship:
            return
        origin = int(owner["project_commit"])
        if origin not in self.submissions:
            self.submissions[origin] = self.service._store.read_scientific_submission(
                mission_id=self.service._mission_id, project_commit=origin)
        publisher, ids = self.submissions[origin]
        if exact not in ids:
            publisher = None
        row = {"id": exact, "origin_project_commit": origin, "submitted_by": publisher,
               "reader_overlap": "unconfirmed"}
        row.update(candidate_attribution(exact.partition(":")[0], publisher, owner["owner"]["document"]))
        if self.reader and self.reader == publisher:
            row["reader_overlap"] = "submitter"
        elif self.reader and self.reader in row.get("candidate_contributors", ()):
            row["reader_overlap"] = "candidate_contributor"
        self.authorship[exact] = row

    def _capture_sources(self, exact, document):
        # Only the revision's authenticated scientific-side navigation.
        # In particular a citation or locator cannot manufacture parentage.
        navigation = document.get("source_navigation", {})
        if (isinstance(navigation, Mapping)
                and navigation.get("schema_version") == "mathematical_research.evidence_source_navigation.v1"
                and navigation.get("relation") == "recorded_capture_scopes"):
            self.captures[exact] = dict.fromkeys(src["handle"] for src in navigation["items"])

    def add(self, item, owner, links, *, document=None):
        exact, kind = item["id"], item["kind"]
        if exact not in self.named:
            self.named.add(exact)
            if len(self.named) <= _MAX_SELECTED:
                self._attribute(exact, owner)
            if kind in {"candidate", "branch"}:
                self.issues[exact] = _issue(kind, document or json.loads(item["readable_content"]))
            if kind == "evidence":
                self._capture_sources(exact, document or json.loads(item["readable_content"]))
        for link in links:
            target = link["target_id"]
            if (link["relationship_kind"] != "revision_predecessor" and
                    target.partition(":")[0] in _KINDS and "@" in target):
                # One owner can be selected in full as well as by part.
                self.sources.setdefault(target, {})[exact, link["source_path"]] = link

    def _helpers(self):
        """Compare verified descriptor lineage only. Never fetch a raw artifact."""
        from .mission_retrieval import _ordinary_read_items

        # Give each selected Evidence a turn before a long first bibliography.
        groups = {}
        total = sum(map(len, self.captures.values()))
        records = list(islice((exact for exact, refs in self.captures.items() if refs), _SOURCE_PREVIEW))
        rounds = zip_longest(*(self.captures[exact] for exact in records))
        inputs = list(islice(((exact, ref, "capture:" + ref.partition(":")[2].partition("#")[0])
                              for refs in rounds for exact, ref in zip(records, refs) if ref), _SOURCE_PREVIEW))
        descriptors = list(dict.fromkeys(descriptor for _, _, descriptor in inputs))
        lineage = {}
        if descriptors:
            for item in _ordinary_read_items(self.service, descriptors, cut=self.cut):
                if item["status"] == "readable":
                    lineage[item["id"]] = json.loads(item["readable_content"]).get("native_lineage", {})
        for exact, artifact, descriptor in inputs:
            family = lineage.get(descriptor, {})
            root, child = family.get("root_thread_id"), family.get("child_thread_id")
            if root and child and root != child:
                groups.setdefault((root, child), []).append((exact, artifact, descriptor))
        return {
            "capture_sources_examined": len(inputs), "capture_sources_remaining": total - len(inputs),
            "helper_material": [{
                "sources": [{"id": owner, "artifact": artifact} for owner, artifact, _ in members],
                "shared_between_records": len({owner for owner, _, _ in members}) > 1,
                "inspect": {"mode": "read", "ids": list(dict.fromkeys(ref for _, _, ref in members)),
                            "purpose": "Check the recorded helper lineage and the exact material used."},
            } for members in groups.values()],
        }

    def _participants(self):
        shared = {}
        for record in self.authorship.values():
            for key in ("submitted_by", "candidate_origin"):
                participant = record.get(key)
                if participant:
                    shared.setdefault(participant, {})[record["id"]] = None
        return [{"participant_id": participant, "ids": list(ids)}
                for participant, ids in shared.items() if len(ids) > 1]

    def finish(self):
        from .mission_retrieval import _ordinary_read_items, working_record_navigation

        if not self.named:
            return None
        checks, challenges = [], []
        # Track the scope of actual use. Several mentions in the same
        # treatment do not create multiple deductions.
        def rank(target):
            edges = self.sources[target].values()
            if any(_relied(link) for link in edges):
                return 0
            if len({(link["source_id"], link.get("treatment_id")) for link in edges}) > 1:
                return 1
            return 2 if any(_support(link) for link in edges) else 3

        ordered = sorted(self.sources, key=rank)
        selected = ordered[:_SOURCE_PREVIEW]
        for cited in selected:
            links = sorted(self.sources[cited].values(), key=lambda link: (not _relied(link), not _support(link)))
            signals = []
            if any(_relied(link) for link in links):
                signals.append("declared_reliance")
            if len({(link["source_id"], link.get("treatment_id")) for link in links}) > 1:
                signals.append("shared_reference")
            if any(_support(link) for link in links):
                signals.append("supporting_reference")
            kind = cited.partition(":")[0]
            current = (None if cited in self.unavailable else
                       _current(self.service, cited, cut=self.cut, cache=self.cache))
            reason = None
            parts = []
            repairs = None
            if current is None:
                reason = "Current source unresolved at this cut."
            elif current != cited:
                reason = "Cited version has a different current head. Check what changed."
            if kind in {"branch", "candidate"} or signals or cited in self.unavailable:
                readable = cited in self.named
                if not readable and cited not in self.unavailable:
                    owners = {}
                    item, = _ordinary_read_items(self.service, [cited], cut=self.cut, indexed_owners=owners)
                    readable = item["status"] == "readable"
                    if readable:
                        self._attribute(cited, owners[cited])
                        if kind in {"branch", "candidate"}:
                            self.issues[cited] = _issue(kind, json.loads(item["readable_content"]))
                        elif kind == "evidence":
                            self._capture_sources(cited, json.loads(item["readable_content"]))
                if not readable:
                    reason = "Cited source unresolved at this cut."
                    current = None
                else:
                    if kind == "candidate":
                        nav = working_record_navigation(self.service, cited, cut=self.cut, cache=self.cache,
                                                        known_current=current == cited)
                        repairs = nav.get("linked_repair_candidates")
                        if repairs and reason is None:
                            reason = "Check linked repair Candidates and their scope before reusing this step."
                    if self.issues.get(cited):
                        reason, parts = self.issues[cited]
            uses = {"mode": "contributions", "id": cited, "direction": "incoming",
                    "purpose": "Distinguish affected deductions from other recorded mentions."}
            if reason:
                signals.append("source_notice")
                handles = [cited] + ([current] if current and current != cited else [])
                checks.append({"cited_by": list(dict.fromkeys(link["source_id"] for link in links)),
                               "recorded_links": links[:_STEP_PREVIEW], "link_count": len(links),
                               "cited": cited, "current": current,
                               "reason": reason, "excerpts": parts,
                               **({"repairs": repairs} if repairs else {}),
                               "uses": uses,
                               "inspect": {"mode": "compare", "ids": handles,
                                           "purpose": "Check the exact source, its scope and subsequent changes"}})
            if signals:
                challenges.append(_challenge(cited, current, links, signals, uses))
        remaining = dict.fromkeys(source for ref in ordered[len(selected):] for source, _ in self.sources[ref])
        return {
            "examined": len(selected), "remaining": len(ordered) - len(selected), "notices": checks,
            "authorship": list(self.authorship.values()),
            "authorship_remaining": len(self.named - self.authorship.keys()),
            "shared_participants": self._participants(), "challenges": challenges, **self._helpers(),
            "inspect_remaining": [{"mode": "contributions", "id": owner, "direction": "outgoing",
                                   "purpose": "Check recorded roles, newer revisions and repairs beyond the preview."}
                                  for owner in remaining],
            "limits": "Named selections and direct references only. Each treatment has its own scope. "
                      "A change, shared input or support link alone establishes no defect or dependence. "
                      "A submitter may preserve others’ work. A helper group identifies material from one "
                      "child across whole records. Verify actual authors and shared assumptions "
                      "before treating a check as independent. No match or notice clears a claim.",
        }


def source_checks(service, reads, owners, *, cut: int, reader=None):
    from .contribution_retrieval import direct_links

    checks = _SourceChecks(service, cut, reader, {})
    for record in reads:
        if record["status"] != "readable":
            checks.unavailable.add(record["requested_id"])
            continue
        if record["kind"] not in _KINDS or record["id"] in checks.named:
            continue
        owner = owners[record["id"]]
        checks.add(record, owner, direct_links(service, record, cut=cut, owner=owner))
    return checks.finish()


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
    result = {
        "mode": {"const": "compare"}, "purpose": _TEXT, "project_commit_cut": count,
        "coverage": {"type": "object"}, "items": _array({"oneOf": [record, unavailable]}),
        "shared_references": _array(_closed({"target_id": _TEXT, "source_ids": _array(_TEXT, minimum=2)})),
        "shared_reference_count": count, "next_cursor": _nullable(_TEXT),
    }
    return _closed({**result, "source_checks": source_checks_schema()}, required=tuple(result))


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
    service: Any, query: Mapping[str, Any], *, cut: int, position: Any, wait=None,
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
        }, cut=cut, position=position, wait=wait)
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


def _part(service, part, *, cut, kind, document, purpose, indexed_owner):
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
        item, = _research_selected_context(service, selection, cut=cut, indexed_owner=indexed_owner)["items"]
        projection = json.loads(item["readable_content"])
        account = projection["treatments"][key]
        values = [(k, account[k]) for k in ("question", "account", "qualifications", "sources") if k in account]
        values.append(("context_qualifications", projection["context_qualifications"]))
        prefix = "/treatments/" + key.replace("~", "~0").replace("/", "~1")
    else:
        field = part["field"]
        aspect = None
        if kind == "evidence" and field.startswith(_COMPARISON_PATH):
            aspect = field[len(_COMPARISON_PATH):]
            if aspect not in SOURCE_COMPARISON_FIELDS or "index" not in part:
                invalid("Select a named source comparison aspect and a zero-based row index.")
            field = "subject.source_comparisons"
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
        if aspect is not None:
            if not isinstance(value, Mapping) or not isinstance(value.get(aspect), str):
                invalid("The selected comparison row does not supply that text.")
            value = value[aspect]
            field += "." + aspect
            prefix += "/" + aspect
        if "offset" in part:
            if not isinstance(value, str) or part["offset"] >= len(value):
                invalid("Offset must point inside the selected text.")
            value = value[part["offset"]:part["offset"] + _EXCERPT_CHARS + 1]
        selection = {"mode": "read", "purpose": purpose, "ids": [part["id"]]}
        values = [(field, value)]
    fragments = []
    for label, value in values:
        text, more = _snippet(value)
        fragment = {"field": label, "text": text, "truncated": bool(part.get("offset")) or more}
        if more and isinstance(value, str) and "field" in part:
            fragment["next_offset"] = part.get("offset", 0) + len(text)
        fragments.append(fragment)
    return selection, fragments, prefix


def _card(
    service: Any, handle: str, *, role: str, query: Mapping[str, Any], cut: int,
    targets: dict[str, set[str]], cache: dict[Any, Any], part: Mapping | None = None,
    checks=None, reuse=False,
) -> dict[str, Any]:
    """Load one record at a time. Never substitute the head for a historical input."""
    from .contribution_retrieval import direct_links
    from .mission_retrieval import _ordinary_read_items, working_record_navigation

    origin = {"role": role, "requested_id": handle}
    key = ("named_input", handle)
    if key in cache:
        item, owners, document, links = cache.pop(key)
    else:
        owners = {}
        item, = _ordinary_read_items(service, [handle], cut=cut, indexed_owners=owners)
        if item["status"] == "readable":
            document = json.loads(item["readable_content"])
            links = (direct_links(service, item, cut=cut, owner=owners[item["id"]])
                     if item["kind"] in _KINDS else [])
    if item["status"] != "readable":
        if checks is not None:
            checks.unavailable.add(handle)
        return {**origin, **item}
    if reuse:
        cache[key] = (item, owners, document, links)

    exact, kind = item["id"], item["kind"]
    result = {
        **origin, "id": exact, "kind": kind, "status": "readable",
        "excerpts": [] if part else excerpts(kind, document, query=query.get("query")),
        "read": {"mode": "read", "purpose": query["purpose"], "ids": [exact]},
    }
    if kind in _KINDS:
        if part is not None:
            result["part"] = part
            result["read"], result["excerpts"], prefix = _part(
                service, part, cut=cut, kind=kind, document=document, purpose=query["purpose"],
                indexed_owner=owners[exact])
            links = [edge for edge in links if edge["source_path"] == prefix
                     or edge["source_path"].startswith(prefix + "/")]
        for link in links:
            targets.setdefault(link["target_id"], set()).add(exact)
        if checks is not None:
            checks.add(item, owners[exact], links, document=document)
        current = _current(service, exact, cut=cut, cache=cache) if "@" in handle else exact
        if kind in ("evidence", "candidate"):
            result.update(working_record_navigation(service, exact, cut=cut, cache=cache,
                                                    known_current=current == exact))
        elif "@" in handle:
            if current and int(current.rpartition("@")[2]) > int(exact.rpartition("@")[2]):
                result["newer_revision"] = {"as_of_project_commit": cut, "handle": current}
        if "newer_revision" in result and part is None:
            current_item, = _ordinary_read_items(service, [result["newer_revision"]["handle"]], cut=cut)
            if current_item["status"] == "readable":
                result["current_excerpts"] = excerpts(kind, json.loads(current_item["readable_content"]))
    result.update(link_count=len(links), links=links[:_LINK_PREVIEW])
    return result


def compare(
    service: Any, query: Mapping[str, Any], *, cut: int, position: Any, sign=None, reader=None, wait=None,
) -> tuple[dict[str, Any], Any]:
    """Create one page. The shared reader binds the page to the current caller and cut."""
    targets: dict[str, set[str]] = {}
    cache: dict[Any, Any] = {}
    named = [(handle, None) for handle in query.get("ids", ())]
    named.extend((part["id"], part) for part in query.get("parts", ()))
    cards = []

    def select_named():
        checks = _SourceChecks(service, cut, reader, cache)
        remaining = Counter(handle for handle, _ in named)
        for handle, part in named:
            remaining[handle] -= 1
            cards.append(_card(service, handle, role="selected", query=query, cut=cut,
                               targets=targets, cache=cache, part=part, checks=checks,
                               reuse=remaining[handle] > 0))
        with operation_timing_stage("read_navigation"):
            return checks.finish()

    # A bad part must still fail before contacting a reader. If the search
    # actually releases the snapshot, discard those preliminary projections.
    # Derive the cards, correction links and shared references together with
    # the leads under the reopened authority at the original cut.
    preview = select_named()

    @contextmanager
    def named_wait(selected_cut, *, project):
        nonlocal preview
        cards.clear()
        targets.clear()
        cache.clear()
        preview = None
        with wait(selected_cut, project=project):
            yield
        preview = select_named()

    discovery_wait = named_wait if named and wait is not None else wait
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
        result = explore(service, request, cut=cut, sign=sign, wait=discovery_wait)
        coverage.update(basis="selected_and_discovery" if cards else "discovery",
                        discovery=result, comparison_scope=(
                            "Leads are separate from the selected arguments. Use the returned discover selections "
                            "for continuations. Check exact editions, hypotheses and failed transfers independently."))
    if "query" in query:
        leads, search, after = _suggestions(service, query, cut=cut, position=position, wait=discovery_wait)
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
        **({"source_checks": preview} if preview else {}),
    }, after
