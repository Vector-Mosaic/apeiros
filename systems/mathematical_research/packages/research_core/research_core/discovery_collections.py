"""Discovery over the readable collections of one scientific invocation.

Only socket I/O overlaps. Participant searches can leave the Store while
waiting for untrusted candidates. The same thread and authenticated delivery
snapshot qualify every lead, notice and refill. Readers rank independently. A delayed
page can be continued only after its reader has selected a precise method
and generation. There are no saved grants, messages or result files here.
"""
from __future__ import annotations

import asyncio
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from itertools import zip_longest
import json
import os
import time
from typing import Any

from . import mission_discovery as reader
from .discovery_continuity import enrolled_lineage
from .mission_bridge_worker import discovery_pause_probe
from .operation_timing import operation_timing_stage
from .workspace_store import WorkspaceIntegrityError


# Ordinary searches, including one reader and already bound continuations,
# share the same opportunity to return useful pages and defer slow work.
# Only a Host hold can shorten complete delivery, including signed followups.
DEFAULT_DELIVERY = "progressive"
PAUSE_POLL_SECONDS = 0.25
EARLY_GRACE_SECONDS = 0.35
# A page from a different question, or an empty lexical match, cannot
# decide whether a mathematical question has received anything useful.
EXPLORATION_GRACE_SECONDS = 10.0
STATUS_TIMEOUT_SECONDS = 2.0
PREVIEW_SIZE = 3
PREVIEW_CHARACTERS = 512
_DESCRIPTION = {
    "project": "Current project research and locally acquired literature. Internal selects project work alone.",
    "shared-library": "Shared mathematical literature and source datasets. Check publication, edition and coverage.",
    "mission-archive": "Published editions of earlier Missions, including working, corrected and superseded material. No authority transfers.",
}
_UNAVAILABLE = ("research_discovery_unavailable", "embedding_pressure_deferred")
# A distinct signed domain from a one-reader cursor, using the same discover
# request. Keep the caller's actual scope, including *omission* of a selector.
RESUME_PREFIX = "inquiry."


def participant_wait(service, stack: ExitStack, authority):
    """Release only the participant's own read scope before any source qualification.

    Enter and leave both transactions on the caller's stack. An asyncio task
    inherits a copy of its context and cannot end the caller's native proofs.
    A concurrent filing can move the head but cannot replace the selected cut.
    """
    @contextmanager
    def waiting(cut, *, project):
        selected = dict(service._store.read_root_retrieval_cut(cut_project_commit=cut))
        head = selected.pop("observed_project_commit")
        lineage = enrolled_lineage(service, selected["root_identity"]) if project else None
        stack.close()
        with operation_timing_stage("read_discovery_wait"):
            yield
        stack.enter_context(service._store.direct_recovery_read_scope())
        with operation_timing_stage("read_authority"):
            current = service._participant_authority_in_snapshot(authority.binding)
            if current.authority_sha256 != authority.authority_sha256:
                reader._error("research_read_inactive", "Participant authority changed during Discovery.")
            reopened = dict(service._store.read_root_retrieval_cut(cut_project_commit=cut))
            if (reopened.pop("observed_project_commit") < head or reopened != selected
                    or (project and enrolled_lineage(service, selected["root_identity"], refresh=True) != lineage)):
                raise WorkspaceIntegrityError("Discovery lost the original scientific cut or index enrollment")

    return waiting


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


def _automatic(query: dict, names: list[str]) -> bool:
    """Only unqualified multi-reader exploration changes its matching plan.

    Text syntax, known-source lookup, single-reader selection and legacy
    cursors retain the pure lexical route. Never guess intent from a purpose,
    mathematical topic, language, word count or assignment.
    """
    return (len(names) > 1 and '"' not in query["query"]
            and not query.keys() & {"matching", "text_mode", "exclude", "bibliography", "source_ids"})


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
class _InitialExchange:
    steps: Any
    request: dict
    reply: dict | None = None


@dataclass
class _Page:
    selection: dict
    preview_candidates: int | None = None
    resume: dict | None = None
    first_binding: dict | None = None
    result: dict | None = None
    position: dict | None = None
    reason: str | None = None
    standalone: bool = False
    initial: _InitialExchange | None = None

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
        if self.resume is not None:
            self.position = self.resume
            self.reason = "deferred"
            return
        if self.first_binding is None:
            self.reason = "reader_binding_not_received"
            return
        # No part of this page was delivered. Start at zero even if the first
        # reader round was followed by another to replace a denied occurrence.
        self.position = {k: v for k, v in self.first_binding.items()
                         if k != "ranking_profile" or v is not None}
        self.position["offset"] = 0
        if self.preview_candidates is not None:
            self.position["preview_candidates"] = self.preview_candidates
        self.reason = "deferred"

    def failed(self, exc) -> None:
        if not self.standalone and self.resume is not None and exc.code == "research_read_cursor_invalid":
            # The group has already passed caller/query/cut authentication.
            # A reader can retire one of its generations independently. Do
            # not sign that page again or discard another reader's results.
            self.reason = "reader_selection_expired"
            return
        if exc.code not in _UNAVAILABLE:
            raise exc
        if self.first_binding is not None or self.resume is not None:
            self.detach()
        self.reason = exc.code


async def _line(stream: asyncio.StreamReader) -> dict:
    data = await stream.readline()
    if not data.endswith(b"\n") or len(data) > reader.MAX_RESPONSE_BYTES:
        raise ValueError("Invalid Discovery envelope")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("Invalid Discovery reply")
    return result


async def _exchange(lane: _Lane, page: _Page, payload: dict, early: bool, *, bounded: bool) -> dict:
    external = None if lane.name == "project" else lane.name
    path = reader.reader_path(external)
    # Preserve method identity even when a requested complete ranking
    # encounters pressure. Only an actual reader acknowledgement can pin it.
    announce = payload["operation"] == "search" and (
        early or payload.get("matching") in ("description", "combined"))
    request = {**payload, "announce_selection": True} if announce else payload
    # A cursor commits to the method and generation, not a pending job.
    # Only the first bounded offer may leave inference unstarted. A
    # resumed first page still at zero must make progress after disconnect.
    if (bounded and announce and page.resume is None and page.first_binding is None
            and payload.get("offset") == 0 and payload.get("matching") in ("description", "combined")):
        request["defer_unstarted"] = True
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


async def _receive(service: Any, cut: int, page: _Page, lane: _Lane, first: bool, early: bool, *,
                   bounded: bool) -> None:
    from .mission_interface import MissionInterfaceError
    if not first:
        await lane.ready.wait()
        if lane.binding is None:
            page.reason = "collection_snapshot_unavailable"
            return
    initial = page.initial
    steps = (initial.steps if initial is not None else reader.reader_steps(
        service, page.selection, cut=cut, position=page.resume, index_binding=lane.binding,
        preview_candidates=page.preview_candidates))
    try:
        reply = initial.reply if initial is not None else None
        while True:
            if initial is not None and reply is None:
                # Another question on this collection may already have
                # received the actual generation, including by announcement.
                payload = initial.request
                if lane.binding is not None:
                    if any(k in payload and payload[k] != v for k, v in lane.binding.items()):
                        raise WorkspaceIntegrityError("Discovery lost its selected collection generation")
                    payload = {**payload, **lane.binding}
            else:
                try:
                    payload = steps.send(reply)
                except StopIteration as finished:
                    page.result, page.position = finished.value
                    return
            try:
                with reader.wire_timing(lane.name):
                    reply = await _exchange(lane, page, payload, early, bounded=bounded)
                if initial is not None and initial.reply is None:
                    initial.reply = reply
                    return
            except (OSError, ValueError, UnicodeError):
                if page.first_binding is not None or page.resume is not None:
                    page.detach()
                page.reason = "research_discovery_unavailable"
                return
    except MissionInterfaceError as exc:
        page.failed(exc)
    finally:
        if initial is None:
            steps.close()
        if first:
            lane.ready.set()


def _shorten_after_lead(delivery: str, group: list[_Page]) -> bool:
    return delivery == "early" or (delivery == "progressive" and not any(
        page.selection.get("matching") in ("description", "combined") for page in group))


def _request_pages(service, cut, questions, delivery, wait, *, catalog=False):
    """Collect the first wire replies with no scientific transaction held.

    A question whose first qualified lead advances a deadline still needs the
    ordinary interleaved reader. A single page cannot shorten another wait,
    even for explicit early delivery. Keep mixed batches interleaved when
    one of their questions depends on the time of its first qualified lead.
    """
    from .mission_interface import MissionInterfaceError

    single = len(questions) == 1 and len(questions[0]) == 1
    if wait is None or (not single and any(_shorten_after_lead(delivery, group) for group in questions)):
        asyncio.run(_collect(service, cut, questions, delivery=delivery, catalog=catalog))
        return
    with ExitStack() as readers:
        for group in questions:
            for page in group:
                steps = readers.enter_context(closing(reader.reader_steps(
                    service, page.selection, cut=cut, position=page.resume,
                    preview_candidates=page.preview_candidates)))
                try:
                    request = next(steps)
                except MissionInterfaceError as exc:
                    page.failed(exc)
                    continue
                if request["operation"] != ("status" if catalog else "search"):
                    raise WorkspaceIntegrityError("Unexpected Discovery operation before delivery")
                page.initial = _InitialExchange(steps, request)
        prepared = [[page for page in group if page.initial is not None] for group in questions]
        if not any(prepared):
            return
        project = any(page.selection["collection"] == "project" for group in prepared for page in group)
        with wait(cut, project=project):
            started = time.monotonic()
            asyncio.run(_collect(service, cut, prepared, delivery=delivery, started=started, catalog=catalog))
        # No reader has seen these replies. Resume its original generator once
        # under current authority, retaining each lane's authenticated pin.
        # A denied hit can require a refill within this same delivery snapshot.
        ready = [[page for page in group if page.initial.reply is not None] for group in prepared]
        if any(ready):
            asyncio.run(_collect(service, cut, ready, delivery=delivery, started=started, catalog=catalog))


async def _collect(service: Any, cut: int, questions: list[list[_Page]], *,
                   delivery: str, catalog: bool = False, started: float | None = None) -> None:
    """Overlap socket work, sharing only the selected generation across questions.

    The first useful reply can shorten the wait for its own question only.
    While another inquiry still needs time we can keep accepting replies for
    earlier ones at no extra delay. Do not discard work at an intermediate
    deadline or cancel a generation announcer with other questions waiting.
    """
    lanes: dict[str, _Lane] = {}
    pending = {}
    loop = asyncio.get_running_loop()
    probe = None if catalog else discovery_pause_probe()
    bounded = delivery != "complete" and not catalog
    began = time.monotonic() if started is None else started
    deadline = (began + STATUS_TIMEOUT_SECONDS if catalog else
                began + EXPLORATION_GRACE_SECONDS if bounded else None)
    stops = [deadline] * len(questions)
    # A subset of replies can be lexical even when its original question
    # included a semantic method. Preserve the original delivery deadline.
    short = [started is None and _shorten_after_lead(delivery, group) for group in questions]
    try:
        for index, pages in enumerate(questions):
            for page in pages:
                name = page.selection["collection"]
                first = name not in lanes
                if first:
                    lanes[name] = _Lane(name)
                lane = lanes[name]
                if page.resume is not None:
                    # A signed resumption already knows the generation, even
                    # when this method's reader cannot answer on this call.
                    lane.bind(page.resume, page.resume)
                if page.initial is not None and page.initial.reply is not None:
                    lane.bind(page.initial.request, page.initial.reply)
                task = loop.create_task(_receive(
                    service, cut, page, lane, first, bounded or probe is not None, bounded=bounded))
                pending[task] = (index, page)
        while pending:
            timeout = None if deadline is None else max(
                0.0, max(stops[i] for i, _ in pending.values()) - time.monotonic())
            interval = timeout
            if probe is not None and (interval is None or interval > PAUSE_POLL_SECONDS):
                interval = PAUSE_POLL_SECONDS
            done, _ = await asyncio.wait(pending, timeout=interval, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                parked = probe is not None and probe()
                if not parked and (timeout is None or timeout > interval):
                    continue
                for task, (_, page) in pending.items():
                    task.cancel()
                    page.detach()
                    if parked:
                        page.reason = "mission_parked"
                break
            for task in done:
                task.result()
                i, page = pending.pop(task)
                if short[i] and page.result is not None and page.result["items"]:
                    short[i] = False
                    stops[i] = min(deadline, time.monotonic() + EARLY_GRACE_SECONDS)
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
def _status(service: Any, cut: int, purpose: str, *, compact: bool, wait=None) -> list[dict]:
    pages = [_Page({"mode": "discovery_status", "purpose": purpose, "collection": name}) for name in enrolled()]
    _request_pages(service, cut, [pages], "complete", wait, catalog=True)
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


def usage_collections(service: Any, cut: int, *, wait=None) -> list[dict]:
    return _status(service, cut, "Check declared coverage, gaps and edition status", compact=True, wait=wait)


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
        pin = page.first_binding or page.resume or {}
        result = _envelope(page.selection, cut, state="deferred" if page.position else "unavailable",
                           coverage={"reason": page.reason, "index_id": pin.get("index_id")},
                           snapshot=pin.get("snapshot"), recipe=pin.get("recipe_id"),
                           method={"ranking_profile": pin.get("ranking_profile")}, items=[])
    if page.position is not None:
        result["next_cursor"] = sign(page.selection, page.position)
    elif page.result is None:
        # There is no authority to issue a cursor before acknowledgement.
        # Retrying an automatic preview must not silently buy a deep search.
        retry = dict(page.selection)
        if page.preview_candidates is not None:
            retry["ranking_depth"] = "preview"
        result["coverage"]["fresh_search"] = retry
    if page.preview_candidates is not None:
        result["candidate_scope"]["preview_candidates"] = page.preview_candidates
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


def _route(page: _Page, cut: int, sign) -> tuple[dict, list]:
    result = _page_result(page, cut, sign)
    coverage = dict(result["coverage"])
    declarations = coverage.pop("declared_input_groups", [])
    coverage.pop("declaration_format", None)
    coverage.pop("project_commit_cut", None)
    if declarations:
        coverage["declared_scope"] = _summary([
            {**group["shared"], **item} for group in declarations for item in group["declarations"]
        ])
    details = None
    if result["items"]:
        position = {"index_id": coverage["index_id"], "snapshot": result["snapshot"],
                    "recipe_id": result["recipe_id"], "offset": 0}
        if page.selection["matching"] in ("description", "combined"):
            position["ranking_profile"] = result["candidate_scope"]["ranking_profile"]
        if page.preview_candidates is not None:
            position["preview_candidates"] = page.preview_candidates
        details = sign(page.selection, position)
    route = {"state": result["state"], "snapshot": result["snapshot"],
             "recipe_id": result["recipe_id"], "candidate_scope": result["candidate_scope"],
             "index_id": coverage.pop("index_id", None), "coverage": coverage,
             "selection": page.selection, "details_cursor": details, "next_cursor": result["next_cursor"]}
    return route, result["items"]


def _interleave(routes: list[tuple[dict, list]], limit: int) -> list[dict]:
    """Keep a single bounded preview. Match only identical qualified passages.

    One channel may group other occurrences under a lead. Keep the actual
    representative, its notices and its own match basis intact. Both full
    pages can be reopened even when only one preview fits.
    """
    methods: dict[str, list[str]] = {}
    for route, items in routes:
        for hit in items:
            methods.setdefault(hit["read"]["handle"], []).append(route["selection"]["matching"])
    leads = {}
    for row in zip_longest(*(items for _, items in routes)):
        for hit in row:
            if hit is not None:
                key = hit["read"]["handle"]
                leads.setdefault(key, {**hit, "found_by": methods[key]})
                if len(leads) == limit:
                    return list(leads.values())
    return list(leads.values())


def _grouped(query: dict, cut: int, scope: str, pages: list[_Page], sign, *, delivery: str) -> dict:
    readers = {}
    for page in pages:
        readers.setdefault(page.selection["collection"], []).append(_route(page, cut, sign))
    groups, hits, states = [], [], []
    automatic = len(pages) > len(readers)
    for name, routes in readers.items():
        states.extend(r["state"] for r, _ in routes)
        if automatic:
            # Surface a useful page first, otherwise a continuation or a
            # concrete gap before declaring an empty search. Prefer the
            # description on ties. Never compare scores across methods.
            order = ("present", "deferred", "unavailable", "none")
            routes.sort(key=lambda pair: (order.index(pair[0]["state"]),
                                          pair[0]["selection"]["matching"] == "text"))
        primary, items = routes[0]
        selection = primary["selection"]
        if len(routes) > 1:
            other, _ = routes[1]
            primary["other_method"] = other
            items = _interleave(routes, selection["page_size"])
        groups.append({"collection": name, "corpora": selection["corpora"],
                       "item_offset": len(hits), "item_count": len(items), **primary})
        hits.extend(_preview(hit, name, selection["query"]) for hit in items)
    method = {"procedure": "independent_collection_order",
              "meaning": "Each group's item_offset and item_count select its leads. Scores are local to that reader. "
                         "Check discovery_status for full coverage and limitations. An empty page proves no exclusion.",
              "continuation": "Use each selection with cursor set to details_cursor for the full page and notices, "
                              "or next_cursor for a deferred or later page. Without a cursor, coverage.fresh_search "
                              "retries only the missing method at a new cut. A pressure deferral leaves the inquiry "
                              "open. Each preview's read opens its exact passage."}
    if automatic:
        method.update(procedure="parallel_text_and_description",
                      matching="Collections with two methods interleave their previews. See found_by. "
                               "Check both the group and other_method for state, selection and cursors. "
                               "Each details_cursor opens that method's first page, including omitted hits. "
                               "Description previews use a smaller candidate pool. For deeper ranking start a "
                               "fresh search with matching=description.")
    coverage = {"scope": scope, "collections": groups, "delivery": delivery,
                "all_responded": all(s in ("present", "none") for s in states)}
    # Pack only undelivered, acknowledged first pages. A next page after a
    # successful result belongs to its own method, never to the missing set.
    remaining = [[p.selection["collection"], p.selection["matching"], p.position]
                 for p in pages if p.result is None and p.position is not None]
    if remaining:
        # Keep the outer batch's delivery even though it is absent from each
        # entry. A continuation is never an implicit request to wait longer.
        selector = {**query, "delivery": delivery}
        coverage["resume"] = {**selector, "cursor": RESUME_PREFIX + sign(selector, {"remaining": remaining}, grouped=True)}
        method["continuation"] = ("Pass coverage.resume as the retrieve selection for only the outstanding "
                                  "bound pages. Keep earlier leads. " + _RESUME_GUIDANCE + " " + method["continuation"])
    if any(p.result is None and p.position is None for p in pages):
        coverage["fresh_search_required"] = [
            {"collection": p.selection["collection"], "matching": p.selection["matching"], "reason": p.reason}
            for p in pages if p.result is None and p.position is None]
    return reader.page_delivery(
        _envelope(query, cut, state=_overall(states), items=hits, coverage=coverage, method=method),
        pending=len(remaining), unbound=len(coverage.get("fresh_search_required", ())),
        later=sum(p.result is not None and p.position is not None for p in pages),
    )


@operation_timing_stage("read_discovery")
def resume(service: Any, query: dict, *, cut: int, position: dict, sign, wait=None) -> dict:
    """Reopen one authenticated inquiry. Never re-enumerate the default scope."""
    pages = []
    for name, matching, start in position["remaining"]:
        selection = _selected({**query, "matching": matching}, name, True)
        page = _Page(selection, preview_candidates=start.get("preview_candidates"), resume=start)
        pages.append(page)
    delivery = query.get("delivery", DEFAULT_DELIVERY)
    _request_pages(service, cut, [pages], delivery, wait)
    return _grouped(query, cut, "remaining", pages, sign, delivery=delivery)


def single_page(service: Any, query: dict, *, cut: int, position, delivery: str, sign, wait=None) -> dict:
    """One exact method. Verify the ordinary cursor before entering this path."""
    width = (position.get("preview_candidates") if isinstance(position, dict)
             else reader.PREVIEW_CANDIDATES if query.get("ranking_depth") == "preview" else None)
    page = _Page({"collection": "project", **query}, preview_candidates=width,
                 resume=position, standalone=True)
    _request_pages(service, cut, [[page]], delivery, wait)
    return _single_result(page, cut, sign, delivery=delivery)


_RESUME_GUIDANCE = ("Resume later when needed. To wait in one call, set delivery=complete on the full "
                    "coverage.resume selection. Changing delivery alone preserves the search.")


def _single_result(page: _Page, cut: int, sign, *, delivery: str) -> dict:
    result = _page_result(page, cut, sign)
    result["coverage"]["delivery"] = delivery
    if result["state"] == "deferred":
        result["coverage"]["resume"] = {**page.selection, "delivery": delivery, "cursor": result["next_cursor"]}
        result["candidate_scope"]["continuation"] = _RESUME_GUIDANCE
        if page.standalone:
            # Top-level research-read states use "unavailable" for every
            # unanswered search. Keep method-level deferral in coverage.
            result["coverage"]["method_state"] = result["state"]
            result["state"] = "unavailable"
    if page.result is None:
        return reader.page_delivery(result, pending=int(page.position is not None), unbound=int(page.position is None))
    return result


def explore(service: Any, query: dict, *, cut: int, sign, single_default: str = DEFAULT_DELIVERY, wait=None) -> dict | None:
    """None delegates ordinary single-scope requests to the original reader."""
    batch = query["mode"] == "discover_batch"
    if query["mode"] == "discovery_status":
        if "collection" in query:
            return None
        statuses = _status(service, cut, query["purpose"], compact=False, wait=wait)
        return _envelope(query, cut, state=_overall([doc["state"] for doc in statuses]), items=[],
                         coverage={"scope": "all_applicable", "collections": statuses})
    selections = ([{"mode": "discover", "purpose": query["purpose"], **entry} for entry in query["queries"]]
                  if batch else [query])
    plans = []
    for selection in selections:
        scope, names = _scope(selection)
        if scope is None and not batch:
            return None
        width = reader.PREVIEW_CANDIDATES if selection.get("ranking_depth") == "preview" else None
        pages = [_Page(_selected(selection, name, scope is not None), preview_candidates=width)
                 for name in names]
        if scope and _automatic(selection, names):
            # Bind using the inference-free path. The other searches on this
            # reader use that exact generation, including mixed batches.
            pages.extend(_Page(_selected({**selection, "matching": "description"}, name, True),
                               preview_candidates=reader.PREVIEW_CANDIDATES)
                         for name in names)
        plans.append((selection, scope, pages))
    return _run_plans(service, query, plans, cut=cut, sign=sign, single_default=single_default, wait=wait)


@operation_timing_stage("read_discovery")
def _run_plans(service: Any, query: dict, plans: list, *, cut: int, sign, single_default: str, wait=None) -> dict:
    batch = query["mode"] == "discover_batch"
    pages = [page for _, _, group in plans for page in group]
    names = {page.selection["collection"] for page in pages}
    one = len(names) == 1
    delivery = query.get("delivery", single_default if one else DEFAULT_DELIVERY)
    if (one and delivery == "complete" and discovery_pause_probe() is None
            and all(scope is None for _, scope, _ in plans)):
        # Preserve single-index batches, including the scoped operator and
        # deployments with only the project reader. Each query is rechecked.
        binding = None
        for page in pages:
            page.result, page.position = reader.retrieve(service, page.selection, cut=cut,
                                                          position=None, index_binding=binding,
                                                          wait=wait if binding is None else None)
            binding = _index({"index_id": page.result["coverage"]["index_id"], "snapshot": page.result["snapshot"]})
    else:
        _request_pages(service, cut, [group for _, _, group in plans], delivery, wait)

    answers = []
    for index, (entry, scope, group) in enumerate(plans):
        result = (_grouped(entry, cut, scope, group, sign, delivery=delivery)
                  if scope else _single_result(group[0], cut, sign, delivery=delivery))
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
                             "continuation": "Use each result.coverage.resume for its missing pages. Each method retains its own later pages."})
