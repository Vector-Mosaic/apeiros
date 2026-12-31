"""Route exact scientific changes to the work they touch, outside the writer.

One chronological journal walk supplies the Host's internal routing facts or
an explicitly requested, scoped participant view. Scientific references stay
at the first cut. Each page resolves today's holder and executive separately.
The cursor selects a position, never a participant or a grant.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json

from .contribution_retrieval import (
    _KINDS, _owner_hits, _semantic_role, _standing, candidate_attribution, direct_links,
)
from .json_support import canonical_json_bytes
from .mission_organization import _assignment_chain, _work_disposition, authorize_inspection
from .mission_retrieval import _exact_read, _ref_handle
from .scientific_comparison import excerpts
from .scientific_connections import describe, focus_call, is_objection, is_repair, validate_incoming
from .workspace_store import WorkspaceIntegrityError


# Work per page, independent of the size of the journal, fan-out of a
# premise or number of participants. No global per-save query or extra index.
_JOURNAL = 64
_SOURCES = 12
_TARGETS = 24
_REVERSE_PAGES = 2
_REVERSE_SIZE = 12
_LIMITS = (
    "Direct recorded links and uses of revised, repaired or challenged sources, including earlier work "
    "of current assignments. A citation can be disagreement. A challenge can leave part of the result "
    "intact. Check the exact step and assumptions. Uses outside the recorded links can be missing. "
    "One changed revision can affect several records. This view follows your own current work or team, "
    "even for Role1. Organization is current on each page. After a transfer start again without after, "
    "using since from before the changes to the incoming work, not your former team's reading position. "
    "Follow next_after even on empty pages. After examining the interval and checking omissions, "
    "use updates_after_examination for the next interval. No acknowledgement is recorded."
)


def _position_key(scope, text):
    return hashlib.sha256(canonical_json_bytes([scope, text])).hexdigest()


def _position(scope, current, since, after):
    """Bind a keyset to this query, identity and original scientific cut."""
    if after is None:
        return current, since, 0, 0, None
    try:
        key, text = after
        if (not isinstance(after, list) or not isinstance(text, str)
                or key != _position_key(scope, text)):
            raise ValueError()
        position = json.loads(text)
        cut, through, member, target, incoming = position
        if (not isinstance(position, list)
                or not all(type(n) is int for n in (cut, through, member, target))
                or not since <= through < cut <= current or member < 0 or target < 0
                or incoming is not None and not isinstance(incoming, str)):
            raise ValueError()
        if incoming:
            validate_incoming(incoming, cut)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError("Use the complete next_after pair for this caller and the same affected selection.") from exc
    return position


def _work(state, contributor, authority):
    """An old author's identity points to continuing work, never grants access."""
    if not contributor:
        return None
    origin = state.read("participant", contributor, optional=True)
    if origin is None:
        return None
    author = origin["document"]
    if author["role"] not in {"role1", "executive", "researcher", "helper"}:
        return None
    chain = []
    if author["assignment_id"]:
        # A helper's continuing scientific question belongs to its researcher,
        # or to the executive for a helper reporting to a responsibility.
        chain = list(_assignment_chain(state, author["assignment_id"]))
        if any(x["document"].get("formal_scope") is not None for x in chain):
            return None
        responsibility = chain[0]["document"]["responsibility_id"]
        while chain and chain[0]["document"]["role"] == "helper":
            chain.pop(0)
        if chain and chain[0]["document"]["role"] != "researcher":
            return None
    else:
        responsibility = author["responsibility_id"]
    if authority is not None:
        # The personal view is narrower than Role1's inspection power. Keep
        # the full Mission available through the existing changes reader.
        if responsibility != authority.responsibility_id:
            return None
        if authority.assignment_id and not any(
                x["document"]["record_id"] == authority.assignment_id for x in chain):
            return None
    executive = state.read("responsibility", responsibility)
    chain.append(executive)
    head = chain[0]
    work = head["document"]
    kind, identity = work["record_kind"], work["record_id"]
    if authority is not None:
        authorize_inspection(state, authority.binding, kind, identity)
    disposition, _ = _work_disposition([x["document"] for x in chain])
    return {
        "kind": kind, "id": identity, "revision": head["revision"],
        "responsibility_id": responsibility, "holder_participant_id": work["current_holder_participant_id"],
        "executive_participant_id": executive["document"]["current_holder_participant_id"],
        "work_disposition": disposition, "lifecycle": work["lifecycle"],
    }


class _Read:
    """One held read only. Never cache scientific or organization access across requests."""

    def __init__(self, service, cut, authority):
        self.service = service
        self.store = service._store
        self.cut = cut
        self.state = service._organization_state()
        self.authority = authority
        self.work = {}
        self.submissions = {}
        self.references = {}
        self.omissions = []

    def affected(self, publisher):
        if publisher not in self.work:
            self.work[publisher] = _work(self.state, publisher, self.authority)
        return self.work[publisher]

    def record(self, handle, *, reference_only=False):
        # A reference index hit proves identity, not current readability.
        # Resolve even a bare target through the normal security disposition
        # before crediting a participant or exposing a digest for that target.
        if reference_only and handle in self.references:
            return self.references[handle]
        owners = {}
        item = _exact_read(self.service, handle, source_project_commit=self.cut,
                           canonical_cut=self.cut, indexed_owners=owners)
        if item["status"] != "readable":
            # A skipped record may belong outside the requesting scope.
            self.omissions.append(item["reason"])
            return None
        source = owners.get(handle)
        if (source is None or item["id"] != handle or _ref_handle(source["owner"]["reference"]) != handle
                or source["project_commit"] > self.cut):
            raise WorkspaceIntegrityError("Change source differs from the authenticated revision.")
        kind = item["kind"]
        origin = source["project_commit"]
        if origin not in self.submissions:
            self.submissions[origin] = self.store.read_scientific_submission(
                mission_id=self.service._mission_id, project_commit=origin)
        publisher, members = self.submissions[origin]
        ref = self.references[handle] = {
            "id": handle, "kind": kind, "reference": dict(source["owner"]["reference"]),
            "origin_project_commit": origin, "contributor": publisher if handle in members else None,
        }
        if reference_only:
            return ref
        doc = json.loads(item["readable_content"])
        links = direct_links(self.service, item, cut=self.cut, owner=source)
        result = {**ref, "links": links, "semantic_role": _semantic_role(kind, doc),
                  "standing": _standing(kind, doc)}
        if kind == "evidence" and isinstance(doc.get("rigor"), str):
            result["rigor"] = doc["rigor"]
        if self.authority is not None:
            result.update(candidate_attribution(kind, ref["contributor"], source["owner"]["document"]))
            result["excerpts"] = excerpts(kind, doc)[:2]
            head = self.store.read_indexed_observation_reference(
                mission_id=self.service._mission_id, kind=kind, identity=ref["reference"]["identity"],
                revision=None, source_project_commit=self.cut)
            result["current_id"] = _ref_handle(head[0]) if head else None
        return result


def _group_links(source):
    """Group identical targets, preserving distinct paths and judgments."""
    grouped = defaultdict(list)
    for link in describe(source):
        handle = link["target_id"]
        if handle.partition(":")[0] in _KINDS:
            grouped[handle].append(link)
    return sorted(grouped.items())


def _propagate(source, links):
    # A recorded objection can address only part of a claim. Find uses, but
    # do not infer that any particular deduction failed. Formal finding links
    # come from the validated finding subtypes, not unstructured role names.
    return is_objection(source) or any(
        x["interpretation"] in {"previous_revision", "answer_to_finding"}
        or is_repair(x) or x["source_path"] in {
            "/subject/candidate_ref", "/subject/case_ref", "/subject/review_ref",
            "/subject/decision_ref", "/subject/triage_ref", "/subject/prior_review_ref",
        } for x in links)


def _preview(source, links):
    return {
        **{key: source[key] for key in (
            "id", "reference", "origin_project_commit", "contributor", "standing", "semantic_role",
            "rigor", "candidate_origin", "candidate_contributors", "current_id", "excerpts",
        ) if key in source},
        "connections": [{key: edge[key] for key in (
            "source_path", "roles", "interpretation", "treatment_id",
        ) if key in edge} for edge in links[:6]],
        "connections_omitted": max(0, len(links) - 6),
        "all_connections": focus_call(source["id"], "outgoing"),
    }


def _event(reader, source, commit, target, links, work, *, consumer=None, uses=()):
    """The shared dispatch has routing facts only. Content requires an explicit read."""
    row = {
        "id": source["id"], "reference": source["reference"], "contributor": source["contributor"],
        "origin_project_commit": source["origin_project_commit"], "change_project_commit": commit,
        "target_id": target["id"], "target_reference": target["reference"],
        "target_contributor": target["contributor"], "affected_work": work,
        "objection": is_objection(source),
        "interpretations": sorted({link["interpretation"] for link in links}),
    }
    if consumer:
        row["consumer"] = {
            **{key: consumer[key] for key in ("id", "reference", "contributor", "origin_project_commit")},
            "interpretations": sorted({link["interpretation"] for link in uses}),
        }
    if reader.authority is None:
        # The authenticated submitter of this exact revision may be using
        # another assignment’s premise. Resolve its present supervision once
        # per page, including cached misses. Never infer it from attribution.
        return {**row, "source_work": reader.affected(source["contributor"])}
    row.update(_preview(source, links))
    row["roles"] = sorted({role for link in links for role in link["roles"]})
    if consumer:
        row["consumer"].update(_preview(consumer, uses))
    ids = [source["id"], target["id"]]
    if consumer:
        ids.append(consumer["id"])
    for record in (source, consumer):
        if record and record["current_id"]:
            ids.append(record["current_id"])
    purpose = "Check the affected step, the precise assumptions and what survives."
    row["read"] = {"mode": "retrieve", "selection": {
        "mode": "read", "ids": list(dict.fromkeys(ids)), "purpose": purpose}}
    row["compare"] = {"mode": "retrieve", "selection": {
        "mode": "compare", "ids": list(dict.fromkeys(ids)), "purpose": purpose}}
    row["inspect_uses"] = focus_call(target["id"])
    return row


def _uses(reader, target, *, position, size):
    """Seek only this target's exact users. A lexical collision is not a use."""
    hits, more = _owner_hits(
        reader.service, {"id": target}, cut=reader.cut, kinds=_KINDS, scope="retained_history",
        size=size, position=position)
    users = []
    for handle, origin in hits:
        record = reader.record(handle)
        if not record:
            continue
        if record["origin_project_commit"] != origin:
            raise WorkspaceIntegrityError("Indexed consumer differs from its scientific origin.")
        work = reader.affected(record["contributor"])
        if work is None:
            continue
        links = [link for link in describe(record) if link["target_id"] == target]
        if links:
            users.append((record, links, work))
    return users, more


def _scan(service, *, current, since, after, page_size, authority):
    if type(since) is not int or not 0 <= since <= current:
        raise ValueError("Supply since between zero and the current scientific cut.")
    if type(page_size) is not int or not 1 <= page_size <= 200:
        raise ValueError("Affected page size must be 1 through 200.")
    delivery = authority is None
    scope = [service.project_id, service._mission_id, since,
             "delivery" if delivery else [dict(authority.binding), authority.responsibility_id, authority.assignment_id]]
    cut, through, member, offset, incoming = _position(scope, current, since, after)
    reader = _Read(service, cut, authority)
    records = []
    # Only the Host can see this projection. A link-free revision is still
    # scientific activity. Never expand its text or infer a recipient here.
    sources = []
    refresh = False

    def finish(done, index=0, target=0, position=None):
        next_after = None
        if done < cut:
            state = canonical_json_bytes([cut, done, index, target, position]).decode()
            next_after = [_position_key(scope, state), state]
        return {
            "mission_id": service._mission_id, "project_commit_cut": cut,
            "organization_commit_cut": current, "complete_through": done,
            "state": "present" if records else "none", "records": records,
            "omissions": list(dict.fromkeys(reader.omissions)), "next_after": next_after,
            **({"source_activity": {"sources": sources, "security_refresh": refresh}}
               if delivery else {"limits": _LIMITS}),
        }

    if through == cut:
        return finish(cut)
    window = service._store.read_discovery_change_page(
        mission_id=service._mission_id, after_project_commit=through, cut_project_commit=cut, limit=_JOURNAL)
    sources_left, targets_left, reverse_left = _SOURCES, _TARGETS, _REVERSE_PAGES
    # The nested position always denotes the next unexamined item. In
    # particular, "" starts the reverse seek after the direct change was
    # handled. A sparse reverse page must not duplicate the direct delivery.
    for entry in window["entries"]:
        commit = entry["project_commit"]
        if delivery and entry.get("security_refresh"):
            # Discard cached keys from earlier pages. Every source on this
            # page already passed the exact reader in the same snapshot.
            refresh = True
        members = [v for v in entry["membership"] if v["kind"] in _KINDS]
        if member and member >= len(members):
            raise ValueError("Invalid member in the affected continuation.")
        for index in range(member, len(members)):
            if not sources_left or len(records) >= page_size:
                return finish(commit - 1, index)
            sources_left -= 1
            revision = members[index]
            handle = f"{revision['kind']}:{revision['identity']}@{revision['revision']}"
            source = reader.record(handle)
            if source is None:
                offset, incoming = 0, None
                continue
            if source["origin_project_commit"] > commit:
                raise WorkspaceIntegrityError("Change precedes the selected revision.")
            links_by_target = _group_links(source)
            if offset and offset >= len(links_by_target):
                raise ValueError("Invalid target in the affected continuation.")
            for i in range(offset, len(links_by_target)):
                if not targets_left or len(records) >= page_size:
                    return finish(commit - 1, index, i, incoming)
                targets_left -= 1
                target_id, links = links_by_target[i]
                target = reader.record(target_id, reference_only=True)
                if target is None:
                    incoming = None
                    continue
                if incoming is None:
                    work = reader.affected(target["contributor"])
                    if work:
                        records.append(_event(reader, source, commit, target, links, work))
                if _propagate(source, links):
                    if not reverse_left or len(records) >= page_size:
                        return finish(commit - 1, index, i, incoming or "")
                    reverse_left -= 1
                    users, more = _uses(reader, target_id, position=incoming or None,
                                        size=min(_REVERSE_SIZE, page_size - len(records)))
                    for user, edges, work in users:
                        if user["id"] not in (handle, target_id):
                            records.append(_event(reader, source, commit, target, links, work,
                                                  consumer=user, uses=edges))
                    if more is not None:
                        return finish(commit - 1, index, i, more)
                incoming = None
            offset = 0
            if delivery:
                # A reverse seek can split this source across many pages.
                # Emit it exactly where its last target is complete, using
                # only the already authenticated source and submission.
                sources.append({
                    "id": source["id"], "reference": source["reference"],
                    "origin_project_commit": source["origin_project_commit"],
                    "change_project_commit": commit, "contributor": source["contributor"],
                })
        member = 0
    return finish(window["scanned_through"])


def delivery_page(service, *, since, after=None, page_size=12):
    """Internal Host caller in a held read. Validate current recipients again at dispatch."""
    return _scan(service, current=service._store.read_metadata()["current_project_commit"],
                 since=since, after=after, page_size=page_size, authority=None)


def affected_page(service, common, *, authority, after, page_size):
    """Only explicit personal requests. Never inject research into an independent opening."""
    if authority is None or authority.role not in {"researcher", "executive", "role1"}:
        raise PermissionError("Affected work requires a current researcher or executive.")
    facts = authority.material["authorization"]
    if not facts["current_holder"] or facts["preparing"] or facts["work_disposition"] != "continue":
        raise PermissionError("Affected work requires an active, effective holder.")
    page = _scan(service, current=common["project_commit_cut"], since=common["focus"]["since"],
                 after=after, page_size=page_size, authority=authority)
    if page["next_after"] is None:
        from .research_decisions import _focus_call
        page["updates_after_examination"] = _focus_call("affected", since=page["complete_through"])
    return {**common, **page}
