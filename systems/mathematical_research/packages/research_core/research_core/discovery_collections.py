"""Discovery over the readable collections of one scientific invocation.

Only socket I/O overlaps. The same thread and authenticated Store snapshot
qualify every lead, notice and refill. Readers rank independently. A delayed
page can be continued only after its reader has selected a precise method
and generation. There are no saved grants, messages or result files here.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import os
from typing import Any

from . import mission_discovery as reader
from .operation_timing import operation_timing_stage
from .workspace_store import WorkspaceIntegrityError


# This window coalesces near-simultaneous replies after the first result.
# It never interrupts a single-reader request or a requested complete search.
EARLY_GRACE_SECONDS = 0.35
STATUS_TIMEOUT_SECONDS = 2.0
PREVIEW_SIZE = 3
PREVIEW_CHARACTERS = 512
_DESCRIPTION = {
    "project": "Current project research and locally acquired literature. Internal selects project work alone.",
    "shared-library": "Shared mathematical literature and source datasets. Check publication, edition and coverage.",
    "mission-archive": "Published editions of earlier Missions, including working, corrected and superseded material. No authority transfers.",
}
_UNAVAILABLE = ("research_discovery_unavailable", "embedding_pressure_deferred")


def enrolled() -> list[str]:
    """The project reader is intrinsic. Separate collections need a Host binding."""
    return ["project", *(name for name, env in reader._EXTERNAL_COLLECTIONS.items() if os.environ.get(env))]


def _scope(query: dict) -> tuple[str | None, list[str]]:
    if "collections" in query:
        names = query["collections"]
        if ("collection" in query or "cursor" in query or len(set(names)) != len(names)
                or "source_ids" in query and len(names) > 1):
            reader._error("research_discovery_request_invalid",
                          "Use a single collection for an exact source or continuation. Select collection or distinct collections.")
        return "selected_collections", names
    if any(key in query for key in ("collection", "cursor", "source_ids")):
        return None, [query.get("collection", "project")]
    names = enrolled()
    if query["mode"] == "discovery_status":
        return "all_applicable", names
    if query.get("corpora") == ["internal"]:
        return None, ["project"]
    if query.get("corpora") == ["external"]:
        # Published research from earlier Missions is stored as external by
        # the archive. A literature-only request must not inherit those ideas.
        names = [name for name in names if name != "mission-archive"]
    return ("all_applicable" if len(names) > 1 else None), names


def _selected(query: dict, name: str, grouped: bool) -> dict:
    q = {k: v for k, v in query.items() if k not in ("collections", "delivery")}
    q["collection"] = name
    if grouped and q["mode"] == "discover":
        q.setdefault("page_size", PREVIEW_SIZE)
        if name != "project" and "external" in q.get("corpora", []):
            q["corpora"] = ["external"]
    # Validate the entire plan before dispatch, even for a missing service.
    return {**reader.normalize(q), "collection": name}


def _index(reply: dict) -> dict:
    index, snapshot = reply.get("index_id"), reply.get("snapshot")
    if not isinstance(index, str) or not index or type(snapshot) is not int or snapshot < 0:
        raise WorkspaceIntegrityError("Discovery did not identify its selected generation")
    return {"index_id": index, "snapshot": snapshot}


@dataclass
class _Lane:
    name: str
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    binding: dict | None = None

    def bind(self, request: dict, reply: dict) -> None:
        actual = _index(reply)
        if ((self.binding is not None and self.binding != actual)
                or any(k in request and request[k] != v for k, v in actual.items())):
            raise WorkspaceIntegrityError("Discovery batch changed its selected reader or generation")
        self.binding = actual
        self.ready.set()


@dataclass
class _Page:
    selection: dict
    first_binding: dict | None = None
    result: dict | None = None
    position: dict | None = None
    reason: str | None = None

    def acknowledge(self, message: dict, request: dict) -> dict:
        semantic = request["matching"] in ("description", "combined")
        pin = {**_index(message), "recipe_id": message["recipe_id"],
               "ranking_profile": message["ranking_profile"]}
        for key in ("recipe_id", "ranking_profile"):
            value = pin[key]
            if ((semantic and (not isinstance(value, str) or not value))
                    or (not semantic and value is not None)
                    or (key in request and request[key] != value)):
                raise WorkspaceIntegrityError("Reader selected a different Discovery method")
        if self.first_binding is None:
            self.first_binding = pin
        elif pin != self.first_binding:
            raise WorkspaceIntegrityError("Discovery method changed on a page refill")
        return pin

    def detach(self) -> None:
        if self.first_binding is None:
            self.reason = "reader_binding_not_received"
            return
        # No part of this page was delivered. Start at zero even if the first
        # reader round was followed by another to replace a denied occurrence.
        self.position = {k: v for k, v in self.first_binding.items()
                         if k != "ranking_profile" or v is not None}
        self.position["offset"] = 0
        self.reason = "deferred"


async def _line(stream: asyncio.StreamReader) -> dict:
    data = await stream.readline()
    if not data.endswith(b"\n") or len(data) > reader.MAX_RESPONSE_BYTES:
        raise ValueError("Invalid Discovery envelope")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("Invalid Discovery reply")
    return result


async def _exchange(lane: _Lane, page: _Page, payload: dict, early: bool) -> dict:
    external = None if lane.name == "project" else lane.name
    path = reader.reader_path(external)
    announce = early and payload["operation"] == "search"
    request = {**payload, "announce_selection": True} if announce else payload
    raw = json.dumps(request, ensure_ascii=False, allow_nan=False).encode() + b"\n"
    async with asyncio.timeout(reader.READ_TIMEOUT):
        stream, writer = await asyncio.open_unix_connection(path, limit=reader.MAX_RESPONSE_BYTES)
        try:
            writer.write(raw)
            await writer.drain()
            pin = None
            response = await _line(stream)
            if announce and response.get("status") == "search_bound":
                lane.bind(request, response)
                pin = page.acknowledge(response, request)
                response = await _line(stream)
            response = reader.checked_reply(response)
            lane.bind(request, response)
            if pin and any(response.get(k) != v for k, v in pin.items()):
                raise WorkspaceIntegrityError("Search reply differs from its announced binding")
            return response
        finally:
            writer.close()
            await writer.wait_closed()


async def _receive(service: Any, cut: int, page: _Page, lane: _Lane, first: bool, early: bool) -> None:
    from .mission_interface import MissionInterfaceError
    if not first:
        await lane.ready.wait()
        if lane.binding is None:
            page.reason = "collection_snapshot_unavailable"
            return
    steps = reader.reader_steps(service, page.selection, cut=cut, position=None, index_binding=lane.binding)
    try:
        reply = None
        while True:
            try:
                payload = steps.send(reply)
            except StopIteration as finished:
                page.result, page.position = finished.value
                return
            try:
                reply = await _exchange(lane, page, payload, early)
            except (OSError, ValueError, UnicodeError):
                page.reason = "research_discovery_unavailable"
                return
    except MissionInterfaceError as exc:
        if exc.code not in _UNAVAILABLE:
            raise
        page.reason = exc.code
    finally:
        steps.close()
        if first:
            lane.ready.set()


async def _collect(service: Any, cut: int, pages: list[_Page], *, early: bool, catalog: bool = False) -> None:
    lanes: dict[str, _Lane] = {}
    pending = {}
    loop = asyncio.get_running_loop()
    stop = loop.time() + STATUS_TIMEOUT_SECONDS if catalog else None
    try:
        for page in pages:
            name = page.selection["collection"]
            first = name not in lanes
            if first:
                lanes[name] = _Lane(name)
            task = loop.create_task(_receive(service, cut, page, lanes[name], first, early))
            pending[task] = page
        while pending:
            timeout = None if stop is None else max(0.0, stop - loop.time())
            done, _ = await asyncio.wait(pending, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                for task, page in pending.items():
                    task.cancel()
                    page.detach()
                return
            for task in done:
                task.result()
                page = pending.pop(task)
                if early and page.result is not None and stop is None:
                    stop = loop.time() + EARLY_GRACE_SECONDS
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


def _summary(declarations: list[dict]) -> dict:
    """Report observed editions and declared scope without adding overlapping runs."""
    out = {"declarations": len(declarations)}
    editions = []
    external_ids = set()
    gaps = False
    for entry in declarations:
        if entry.get("corpus") == "internal":
            out["project"] = {k: entry[k] for k in (
                "indexed_project_commit", "extraction_completeness", "included_source_families"
            ) if k in entry}
        elif "edition" in entry:
            editions.append({k: entry[k] for k in (
                "edition", "title", "cut", "status", "total_sources", "passages", "scientific_authority",
                "projection", "root", "citation", "selection",
            ) if k in entry})
        else:
            external_ids.update(entry.get("scope_source_ids", []))
            for key in ("dataset_sources_completed", "original_sources_completed"):
                count = entry.get(key)
                if type(count) is int and count > 0:
                    name = "largest_declaration_" + key
                    out[name] = max(out.get(name, 0), count)
            gaps |= bool(entry.get("failed_sources") or entry.get("known_unacquired_sources")
                         or entry.get("status") not in (None, "ok", "complete"))
    if external_ids:
        out["distinct_declared_source_ids"] = len(external_ids)
    if editions:
        out["editions"] = editions
    if gaps:
        out["reported_gaps"] = True
    return out


@operation_timing_stage("read_discovery")
def _status(service: Any, cut: int, purpose: str, *, compact: bool) -> list[dict]:
    pages = [_Page({"mode": "discovery_status", "purpose": purpose, "collection": name}) for name in enrolled()]
    asyncio.run(_collect(service, cut, pages, early=False, catalog=True))
    statuses = []
    for page in pages:
        name = page.selection["collection"]
        doc = {"collection": name, "contents": _DESCRIPTION[name], "selection": page.selection}
        if page.result:
            coverage = page.result["coverage"]
            doc.update(state="present", snapshot=page.result["snapshot"], recipe_id=page.result["recipe_id"],
                       index_id=coverage["index_id"], coverage=(
                           _summary(coverage["declared_inputs"]) if compact else coverage))
        else:
            doc.update(state="unavailable", reason=page.reason)
        statuses.append(doc)
    return statuses


def usage_collections(service: Any, cut: int) -> list[dict]:
    return _status(service, cut, "Check declared coverage, gaps and edition status", compact=True)


def _overall(states: list[str]) -> str:
    if "present" in states:
        return "present"
    if any(state in ("deferred", "unavailable") for state in states):
        return "unavailable"
    return "none"


def _envelope(query: dict, cut: int, *, state: str, items: list, coverage: dict,
              snapshot=None, method=None, recipe=None) -> dict:
    return {"mode": query["mode"], "purpose": query["purpose"], "project_commit_cut": cut,
            "state": state, "snapshot": snapshot, "recipe_id": recipe,
            "coverage": {"project_commit_cut": cut, **coverage},
            "candidate_scope": method or {}, "items": items, "next_cursor": None}


def _page_result(page: _Page, cut: int, sign) -> dict:
    result = page.result
    if result is None:
        pin = page.first_binding or {}
        result = _envelope(page.selection, cut, state="deferred" if page.position else "unavailable",
                           coverage={"reason": page.reason, "index_id": pin.get("index_id")},
                           snapshot=pin.get("snapshot"), recipe=pin.get("recipe_id"),
                           method={"ranking_profile": pin.get("ranking_profile")}, items=[])
    if page.position is not None:
        result["next_cursor"] = sign(page.selection, page.position)
    return result


def _excerpt_start(text: str, channels: list[dict], query: str) -> int:
    """Locate a text match in the original, not in a casefolded display string."""
    offset = next((pos for channel in channels
                   if type(pos := channel.get("first_covering_span_folded_utf8_offset")) is int), None)
    if offset is None and any(channel.get("channel") == "literal" for channel in channels):
        folded = text.casefold()
        start = folded.find(query.casefold())
        if start >= 0:
            offset = len(folded[:start].encode("utf-8"))
    if offset is None or offset <= 0:
        return 0
    if text.isascii():
        i = offset
    else:
        # Folding can expand characters. The reader ranks on folded byte
        # offsets. The preview names the slice in original Unicode characters.
        for i, char in enumerate(text):
            offset -= len(char.casefold().encode("utf-8"))
            if offset < 0:
                break
    return max(0, min(i - PREVIEW_CHARACTERS // 3, len(text) - PREVIEW_CHARACTERS))


def _preview(hit: dict, name: str, query: str) -> dict:
    """Only project a fully qualified hit. Never borrow another member's notices."""
    lead = {k: v for k, v in hit.items() if k not in ("work_matches", "occurrences")}
    lead.update(collection=name, preview=True)
    for key in ("work_matches", "occurrences"):
        if key in hit:
            # The representative is also the first member of an occurrence group.
            others = hit[key][1:] if key == "occurrences" else hit[key]
            lead["other_members"] = len(others)
            lead["other_member_notices"] = sum(len(member.get("known_notices", [])) for member in others)
    source = hit["source"]
    # Retain bibliographic identity, trust, edition and scientific context.
    # Repeated ingestion descriptors and storage bindings belong on the full page.
    lead["source"] = {k: v for k, v in source.items() if k in (
        "source_id", "corpus", "mission_id", "source_commit", "title", "authors", "year",
        "identifiers", "work_id", "edition", "revision", "status", "kind", "trust_class",
    )}
    for field, keep in (
        ("original", ("kind", "sha256", "dataset_revision", "archive")),
        ("metadata", ("project_id", "mission_id", "source_family", "source_handle", "canonical_record",
                      "owner_handle", "edition", "archive_schema", "project", "mission", "cut", "root",
                      "citation", "projection", "scientific_authority", "untrusted", "passage_count",
                      "revision", "standing", "status", "limitations", "qualifications", "version")),
    ):
        if isinstance(source.get(field), dict):
            lead["source"][field] = {k: source[field][k] for k in keep if k in source[field]}
    channels = hit.get("match_basis", [])
    if channels:
        lead["match_basis"] = [
            {k + "_count" if isinstance(v, list) else k: len(v) if isinstance(v, list) else v
             for k, v in channel.items()} for channel in channels
        ]
    passage = hit.get("passage", {})
    text = passage.get("text")
    if isinstance(text, str) and len(text) > PREVIEW_CHARACTERS:
        start = _excerpt_start(text, channels, query)
        lead["passage"] = {k: v for k, v in passage.items() if k != "text"}
        lead["passage"].update(excerpt=text[start:start+PREVIEW_CHARACTERS],
                               excerpt_start=start, text_characters=len(text))
    return lead


def _grouped(query: dict, cut: int, scope: str, pages: list[_Page], sign) -> dict:
    groups, hits = [], []
    for page in pages:
        result = _page_result(page, cut, sign)
        coverage = dict(result["coverage"])
        declarations = coverage.pop("declared_input_groups", [])
        coverage.pop("declaration_format", None)
        coverage.pop("project_commit_cut", None)
        if declarations:
            coverage["declared_scope"] = _summary([
                {**group["shared"], **item} for group in declarations for item in group["declarations"]
            ])
        name = page.selection["collection"]
        details = None
        if result["items"]:
            position = {"index_id": coverage["index_id"], "snapshot": result["snapshot"],
                        "recipe_id": result["recipe_id"], "offset": 0}
            if page.selection["matching"] in ("description", "combined"):
                position["ranking_profile"] = result["candidate_scope"]["ranking_profile"]
            details = sign(page.selection, position)
        groups.append({"collection": name, "corpora": page.selection["corpora"],
                       "item_offset": len(hits), "item_count": len(result["items"]),
                       "state": result["state"], "snapshot": result["snapshot"],
                       "recipe_id": result["recipe_id"], "candidate_scope": result["candidate_scope"],
                       "index_id": coverage.pop("index_id", None), "coverage": coverage,
                       "selection": page.selection, "details_cursor": details, "next_cursor": result["next_cursor"]})
        hits.extend(_preview(hit, name, page.selection["query"]) for hit in result["items"])
    states = [group["state"] for group in groups]
    return _envelope(query, cut, state=_overall(states), items=hits,
        coverage={"scope": scope, "collections": groups,
                  "all_responded": all(s in ("present", "none") for s in states)},
        method={"procedure": "independent_collection_order",
                "meaning": "Each group's item_offset and item_count select its leads. Scores are local to that reader. "
                           "Check discovery_status for full coverage and limitations. An empty page proves no exclusion.",
                "continuation": "Use the group's selection plus cursor set to details_cursor for full passages, members, "
                                "notices and ranking detail or next_cursor to advance or collect a deferred first page. "
                                "Each preview's read opens its exact passage. Excerpts are incomplete."})


def explore(service: Any, query: dict, *, cut: int, sign) -> dict | None:
    """None delegates ordinary single-scope requests to the original reader."""
    batch = query["mode"] == "discover_batch"
    if query["mode"] == "discovery_status":
        if "collection" in query:
            return None
        statuses = _status(service, cut, query["purpose"], compact=False)
        return _envelope(query, cut, state=_overall([doc["state"] for doc in statuses]), items=[],
                         coverage={"scope": "all_applicable", "collections": statuses})
    selections = ([{"mode": "discover", "purpose": query["purpose"], **entry} for entry in query["queries"]]
                  if batch else [query])
    plans = []
    for selection in selections:
        scope, names = _scope(selection)
        if scope is None and not batch:
            return None
        plans.append((selection, scope, [_Page(_selected(selection, name, scope is not None)) for name in names]))
    return _run_plans(service, query, plans, cut=cut, sign=sign)


@operation_timing_stage("read_discovery")
def _run_plans(service: Any, query: dict, plans: list, *, cut: int, sign) -> dict:
    batch = query["mode"] == "discover_batch"
    pages = [page for _, _, group in plans for page in group]
    names = {page.selection["collection"] for page in pages}
    one = len(names) == 1
    if one and all(scope is None for _, scope, _ in plans):
        # Preserve single-index batches, including the scoped operator and
        # deployments with only the project reader. Each query is rechecked.
        binding = None
        for page in pages:
            page.result, page.position = reader.retrieve(service, page.selection, cut=cut,
                                                          position=None, index_binding=binding)
            binding = _index({"index_id": page.result["coverage"]["index_id"], "snapshot": page.result["snapshot"]})
    else:
        asyncio.run(_collect(service, cut, pages, early=not one and query.get("delivery") != "complete"))

    answers = []
    for index, (entry, scope, group) in enumerate(plans):
        result = (_grouped(entry, cut, scope, group, sign) if scope else _page_result(group[0], cut, sign))
        if not batch:
            return result
        answers.append({"query_index": index, "selection": entry if scope else group[0].selection,
                        "result": result})
    snapshots = {}
    for page in pages:
        if page.result:
            snapshots[page.selection["collection"]] = {"snapshot": page.result["snapshot"],
                                                        "index_id": page.result["coverage"]["index_id"]}
        elif page.position:
            snapshots[page.selection["collection"]] = _index(page.position)
    shared = next(iter(snapshots.values()), {}) if one else {}
    return _envelope(query, cut, state=_overall([answer["result"]["state"] for answer in answers]),
                     items=answers, snapshot=shared.get("snapshot"),
                     coverage={**shared, "snapshots": snapshots, "current_source_authority": "rechecked_by_core_for_each_query"},
                     method={"procedure": "independent_first_pages",
                             "continuation": "Continue each query or collection using its own selection and next_cursor with discover."})
