"""Read-only Core source adapter for the separately owned derived search index.

The Rust discovery engine owns extraction, indexing and matching. This bounded
Python adapter reuses Core's exact authenticated readers, rather than teaching a
second database reader the scientific Store contract. It never obtains a writer
or interprets/adopts material. Sink acknowledgements precede durable feed
advancement; a lost acknowledgement only replays idempotent indexing operations.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .evidence_store import cas_relative_path
from .json_support import canonical_json_bytes
from .mission_retrieval import _exact_read, _owner
from .research_model import deep_thaw
from .workspace_store import RawCaptureArtifactUnavailableError, WorkspaceIntegrityError
from .discovery_semantic import (RECIPE, PREVIOUS_RECIPE, LEGACY_RECIPE, canonical_records, canonical_handle,
                                 published_item, semantic_passages)
from .discovery_continuity import enrolled_lineage, index_scope, scientific_binding

SCHEMA = "mathematical_research.internal_discovery_feed.v2"
LEGACY_SCHEMA = "mathematical_research.internal_discovery_feed.v1"
REPO_ROOT = Path(__file__).resolve().parents[5]
OWNER_KINDS = ("mission", "strategy", "branch", "candidate", "context", "evidence", "session", "capture-annotation")
FAMILIES = {"mission": "missions", "strategy": "strategies", "branch": "branches",
            "candidate": "candidates", "context": "contexts", "evidence": "evidence",
            "session": "sessions", "capture-annotation": "capture_annotations",
            "capture-artifact": "capture_artifacts"}
KINDS = {family: kind for kind, family in FAMILIES.items()}
_BINDING_FIELDS = ("project_commit", "root_identity", "root_digest", "transition_head_digest", "canonical_authority_digest")


class FeedStopped(RuntimeError):
    """A requested clean stop left the next replayable page unadvanced."""


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _scope(service: Any, cut: Mapping[str, Any]) -> dict[str, Any]:
    return {"project_id": service.project_id, "mission_id": service._mission_id,
            **{key: deep_thaw(cut[key]) for key in _BINDING_FIELDS}, **index_scope(service, cut)}


def source_identity(binding: Mapping[str, Any], handle: str, *, work: bool = False) -> str:
    identity = handle.rpartition("@")[0] if work and "@" in handle else handle
    return "internal-" + _digest(canonical_json_bytes({
        **{key: binding[key] for key in ("project_id", "mission_id", "root_identity")},
        "handle": identity,
    }))


def text_passages(text: str, *, representation: str) -> list[dict[str, Any]]:
    """Partition without loss; byte locations permit exact contiguous expansion.

    Sixteen KiB bounds each retrieval passage, without claiming a universal
    byte-to-token ratio. The embedding runtime validates actual token counts
    and rejects overflow without truncation. Every source byte remains in
    exactly one passage, with exact offsets retained for context expansion.
    """
    raw = text.encode("utf-8")
    result: list[dict[str, Any]] = []
    start = 0
    while start < len(raw):
        end = min(len(raw), start + 16384)
        while end < len(raw) and raw[end] & 0xC0 == 0x80:
            end -= 1
        if end < len(raw):
            boundary = raw.rfind(b"\n", start + (end - start) // 2, end)
            if boundary >= 0:
                end = boundary + 1
        body = raw[start:end].decode("utf-8")
        ordinal = len(result)
        result.append({"passage_id": f"text-{ordinal}", "ordinal": ordinal,
                       "text": body, "representation": representation,
                       "location": {"utf8_start": start, "utf8_end": end},
                       "extraction_recipe": LEGACY_RECIPE, "qualifications": []})
        start = end
    return result


def _record(service: Any, selector: Mapping[str, Any], cut: int) -> dict[str, Any] | None:
    family, identity = str(selector["source_family"]), str(selector["identity"])
    revision = selector.get("revision")
    if family == "capture_artifacts":
        item = service._store.read_retained_history_record(
            source_family=family, identity=identity, revision=None, cut_project_commit=cut)
    else:
        item = service._store.read_indexed_observation_owner(
            mission_id=service._mission_id, kind=KINDS[family], identity=identity,
            revision=revision, source_project_commit=cut)
    return None if item is None else deep_thaw(item)


def source_from_selector(service: Any, selector: Mapping[str, Any], *, cut: int) -> dict[str, Any] | None:
    """Called inside a held Core snapshot; exported body is already readable."""
    family, identity = str(selector["source_family"]), str(selector["identity"])
    if family not in KINDS:
        return None
    record = _record(service, selector, cut)
    if record is None:
        return None
    kind = KINDS[family]
    revision = record.get("revision")
    handle = f"{kind}:{identity}" + ("" if revision is None else f"@{revision}")
    origin = int(record["project_commit"])
    binding = _scope(service, service._store.read_observation_cut(cut_project_commit=origin))
    metadata: dict[str, Any] = {"project_id": service.project_id,
        "root_identity": binding["root_identity"], "source_handle": handle,
        "source_family": family, "source_binding": scientific_binding(binding)}
    qualifications: list[str] = []
    availability = "available"
    text = ""
    if kind == "capture-artifact":
        capture_id, _, ordinal_text = identity.rpartition("#")
        ordinal = int(ordinal_text)
        capture = service._store.read_raw_capture(capture_id)
        if capture["record"]["mission_id"] != service._mission_id:
            return None
        artifact = next((item for item in capture["artifacts"] if item["ordinal"] == ordinal), None)
        if artifact is None:
            raise WorkspaceIntegrityError("retained capture artifact disappeared")
        original: dict[str, Any] = {"sha256": artifact["blob_sha256"],
            "relative_path": cas_relative_path(artifact["blob_sha256"]),
            "locator": handle, "media_type": "application/octet-stream"}
        metadata["capture_handle"] = handle
        title = str(artifact["logical_name"])
        try:
            descriptor, raw = service._store.read_raw_capture_artifact_bytes(
                cas=service._cas, mission_id=service._mission_id, capture_id=capture_id,
                artifact_ordinal=ordinal)
            original["media_type"] = descriptor["media_type"]
            original["encoding"] = descriptor["encoding"]
            if _digest(raw) != original["sha256"]:
                raise WorkspaceIntegrityError("capture body differs from exact artifact digest")
            if original["media_type"] == "application/pdf":
                availability = "partial"
                qualifications.append("original_pdf_requires_source_linked_extraction")
            else:
                try:
                    encoding = descriptor["encoding"] or "utf-8"
                    text = raw.decode(encoding)
                    if text.encode(encoding) != raw:
                        raise UnicodeError("source encoding is not lossless")
                except (UnicodeError, LookupError):
                    availability = "partial"
                    qualifications.append("original_bytes_available_text_extraction_unavailable")
        except RawCaptureArtifactUnavailableError as exc:
            availability = {"security_disposed": "disposed", "quarantined": "quarantined"}.get(str(exc.disposition), "unavailable")
            qualifications.append("current_custody_" + str(exc.disposition))
        representation = "captured_text"
    else:
        item = _exact_read(service, handle, source_project_commit=cut, include_publication_standing=False)
        if item["status"] == "not_found":
            return None
        metadata["owner_handle"] = handle
        metadata["payload_sha256"] = record["payload_digest"]
        title = identity
        if item["status"] == "readable":
            text = item["readable_content"]
        else:
            availability = "unavailable"
            qualifications.append(str(item["reason"]))
        original = {"sha256": _digest(text.encode("utf-8")), "media_type": "application/json",
                    "encoding": "utf-8", "locator": handle,
                    "meaning": "exact_authorized_semantic_projection_not_private_owner_payload"}
        representation = "semantic_owner_projection"
    metadata["qualifications"] = qualifications
    passages = text_passages(text, representation=representation)
    if kind != "capture-artifact" and availability == "available":
        passages = semantic_passages(json.loads(text), kind=kind, representation=representation)
        metadata["discovery_extraction"] = {"recipe": RECIPE, "complete": True,
            "source_projection_sha256": original["sha256"]}
    return {"source_id": source_identity(binding, handle), "work_id": source_identity(binding, handle, work=True),
            "version": original["sha256"] if revision is None else str(revision),
            "title": title, "corpus": "internal", "mission_id": service._mission_id,
            "source_commit": origin, "original": original, "metadata": metadata,
            "availability": availability, "relations": [],
            "passages": passages}


def source_from_canonical_record(service: Any, record: Mapping[str, Any], *,
                                 authority: Mapping[str, Any], binding: Mapping[str, Any]) -> dict[str, Any]:
    """Canonical records have independent scientific authority, not Store authorship."""
    authority_digest = binding["canonical_authority_digest"]
    handle = canonical_handle(authority_digest, record["family"], record["identity"])
    original_digest = _digest(canonical_json_bytes(record["document"]))
    title = record["document"].get("title", record["identity"]) if isinstance(record["document"], dict) else record["family"]
    return {"source_id": source_identity(binding, handle), "work_id": source_identity(binding, handle, work=True),
        "version": authority_digest, "title": str(title), "corpus": "internal", "mission_id": service._mission_id,
        "source_commit": binding["project_commit"],
        "original": {"sha256": original_digest, "media_type": "application/json", "encoding": "utf-8",
            "locator": handle, "meaning": "exact_authenticated_canonical_record_not_mission_authored_state"},
        "metadata": {"project_id": service.project_id, "root_identity": binding["root_identity"],
            "source_handle": handle, "source_family": "canonical." + record["family"],
            "source_binding": scientific_binding(binding), "source_commit_meaning": "authenticated_availability_cut_not_authorship",
            "canonical_authority": deep_thaw(authority),
            "canonical_record": {key: record[key] for key in ("family", "identity", "json_pointer")}
                | {"authority_digest": authority_digest},
            "discovery_extraction": {"recipe": RECIPE, "complete": True, "source_projection_sha256": original_digest},
            "qualifications": ["schema_owned_record_body_only_referenced_artifacts_not_expanded"]},
        "availability": "available", "relations": [],
        "passages": semantic_passages(record["document"], kind="canonical", representation="canonical_record_projection")}


def _current(service: Any, source: Mapping[str, Any], cut: int) -> bool:
    handle = source["metadata"]["source_handle"]
    kind, identity, revision = service._parse_retrieval_id(handle)
    if kind == "capture-artifact":
        return True
    current = _owner(service, kind, identity, None, source_project_commit=cut)
    return current is not None and current["reference"]["revision"] == revision


def _published_claim_source(service: Any, selector: Mapping[str, Any], evidence: Mapping[str, Any], *,
                            cut: int) -> tuple[dict[str, Any], Mapping[str, Any]] | None:
    """Index the admitted claim's exact document separately from its underlying Evidence."""
    from .intermediate_admission import published_claim_prefix

    if selector["source_family"] != "evidence":
        return None
    prefix = published_claim_prefix(service._mission_id)
    if not selector["identity"].startswith(prefix):
        return None
    selected = {"family": "claims", "identity": selector["identity"][len(prefix):]}
    revision = selector["revision"]
    item = published_item(service, selected, cut=cut, revision=revision)
    if (item is None or item["payload_sha256"] != evidence["metadata"]["payload_sha256"]
        or item["origin_project_commit"] != evidence["source_commit"]):
        raise WorkspaceIntegrityError("published claim differs from authenticated discovery origin")
    binding = evidence["metadata"]["source_binding"]
    index_binding = {**binding, "root_identity": evidence["metadata"]["root_identity"]}
    authority_digest = binding["canonical_authority_digest"]
    handle = item["handle"]
    claim = deep_thaw(item["document"])
    original_digest = _digest(canonical_json_bytes(claim))
    authorization_key = "review_ref" if item["decision_ref"] is None else "decision_ref"
    work_handle = canonical_handle(authority_digest, selected["family"], selected["identity"])
    return ({
        "source_id": source_identity(index_binding, handle), "work_id": source_identity(index_binding, work_handle, work=True),
        "version": str(revision), "title": str(claim.get("title", selected["identity"])),
        "corpus": "internal", "mission_id": service._mission_id, "source_commit": item["origin_project_commit"],
        "original": {"sha256": original_digest, "media_type": "application/json", "encoding": "utf-8",
                     "locator": handle, "meaning": "exact_published_canonical_item_document"},
        "metadata": {"project_id": service.project_id, "root_identity": index_binding["root_identity"],
                     "source_handle": handle, "source_family": "canonical.claims", "source_binding": binding,
                     "canonical_record": {**selected, "revision": revision, "authority_digest": authority_digest,
                                          authorization_key: deep_thaw(item[authorization_key])},
                     "source_commit_meaning": "canonical_item_publication", "qualifications": [],
                     "discovery_extraction": {"recipe": RECIPE, "complete": True,
                                              "source_projection_sha256": original_digest}},
        "availability": "available", "relations": [],
        "passages": semantic_passages(claim, kind="canonical", representation="canonical_record_projection"),
    }, item)


def _private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ValueError("feed state directory must be private and not a symlink")


@contextmanager
def _state_lock(path: Path):
    _private_directory(path.parent)
    fd = os.open(path.with_suffix(path.suffix + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _save(path: Path, value: Mapping[str, Any]) -> None:
    temporary = path.with_name(path.name + f".{os.getpid()}.pending")
    raw = canonical_json_bytes(value) + b"\n"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def _ack(sink: Callable[[dict[str, Any]], Mapping[str, Any]], request: dict[str, Any],
         expected_index_id: str | None = None) -> Mapping[str, Any]:
    response = sink(request)
    if not isinstance(response, Mapping) or response.get("status") != "ok":
        raise RuntimeError("discovery sink did not acknowledge the exact operation; feed cursor preserved")
    if expected_index_id is not None and response.get("index_id") != expected_index_id:
        raise RuntimeError("discovery index incarnation changed; feed cursor preserved")
    return response


def _read_once(_phase: str, read: Callable[..., Any], *args: Any) -> Any:
    """Standalone readers perform each source acquisition once."""
    return read(*args)


def _read_page_plan(service: Any, checkpoint: dict | None, index_id: str, page_size: int, prepared: bool,
                    upgrade_recipe_from: str | None, source_read: Callable[..., Any]) -> tuple:
    """Plan one page under the caller's cursor lock. This scope has no sink or cursor writer."""
    pinned = None

    def plan():
        nonlocal pinned
        # Recreate local state from the same locked checkpoint on each attempt.
        state = checkpoint.copy() if checkpoint is not None else None
        with service._store.direct_recovery_read_scope():
            if pinned is None:
                raw = service._store.read_observation_cut()
                lineage = enrolled_lineage(service, raw["root_identity"])
                if lineage is not None and (checkpoint is None or index_id != lineage["index"]):
                    raise WorkspaceIntegrityError("transferred Discovery requires its original index and feed checkpoint")
                pinned = _scope(service, raw)
            elif _scope(service, service._store.read_observation_cut(cut_project_commit=pinned["project_commit"])) != pinned:
                raise WorkspaceIntegrityError("feed source binding changed during page retry")
            observed = pinned
            identity = {key: observed[key] for key in ("project_id", "mission_id", "root_identity")}
            if upgrade_recipe_from not in (None, LEGACY_RECIPE, PREVIOUS_RECIPE):
                raise ValueError("unsupported discovery feed recipe transition")
            if (state is not None and upgrade_recipe_from is not None
                and state.get("recipe") == upgrade_recipe_from
                and (state.get("schema_version"), upgrade_recipe_from) in
                    ((LEGACY_SCHEMA, LEGACY_RECIPE), (SCHEMA, PREVIOUS_RECIPE))):
                if state.get("identity") != identity or state.get("index_id") != index_id:
                    raise ValueError("feed state belongs to another source incarnation or extraction recipe")
                if state.get("run") is not None or state.get("completed_binding") is None:
                    raise ValueError("finish the retained feed before upgrading its extraction recipe")
                completed = state["completed_binding"]
                if _scope(service, service._store.read_observation_cut(cut_project_commit=completed["project_commit"])) != completed:
                    raise WorkspaceIntegrityError("feed completed source cut changed")
                # Preserve the finished checkpoint and accumulated effects. The
                # explicit upgrade enumerates existing scientific revisions into
                # a new derived recipe; it does not reset the index or vectors.
                state["prior_extraction"] = {key: deep_thaw(state[key]) for key in
                    ("schema_version", "recipe", "completed_binding", "sources_processed", "pages_committed",
                     "canonical", "prior_extraction") if key in state}
                state.update(schema_version=SCHEMA, recipe=RECIPE,
                    run={"binding": observed, "phase": "owners", "after": None})
            if state is not None and (state.get("schema_version") != SCHEMA or state.get("identity") != identity
                                      or state.get("recipe") != RECIPE or state.get("index_id") != index_id):
                raise ValueError("feed state belongs to another source incarnation or extraction recipe")
            if state is None:
                initial_phase = {"phase": "canonical", "after": 0} if prepared else {"phase": "owners", "after": None}
                state = {"schema_version": SCHEMA, "recipe": RECIPE, "identity": identity, "index_id": index_id,
                         "completed_binding": None, "run": {"binding": observed, **initial_phase},
                         "sources_processed": 0, "pages_committed": 0}
            if state["run"] is None:
                completed = state["completed_binding"]
                verified = _scope(service, service._store.read_observation_cut(cut_project_commit=completed["project_commit"]))
                if verified != completed:
                    raise WorkspaceIntegrityError("feed completed source cut changed")
                if completed["project_commit"] == observed["project_commit"]:
                    return state, None
                state["run"] = {"binding": observed, "phase": "delta", "after": completed["project_commit"]}
            run = state["run"]
            if prepared and run["phase"] != "canonical":
                raise WorkspaceIntegrityError("inactive Discovery has no Mission-owner or Capture history")
            cut = run["binding"]["project_commit"]
            if _scope(service, service._store.read_observation_cut(cut_project_commit=cut)) != run["binding"]:
                raise WorkspaceIntegrityError("feed in-progress source cut changed")
            selectors: list[Mapping[str, Any]] = []
            if run["phase"] == "owners":
                batch = service._store.read_owner_content_inventory_page(
                    mission_id=service._mission_id, projection_variant="root", kinds=OWNER_KINDS,
                    source_project_commit=cut, revision_scope="retained_history", after=run["after"], page_size=page_size)
                for item in batch["items"]:
                    ref = item["reference"]
                    selectors.append({"source_family": FAMILIES[ref["kind"]], "identity": ref["identity"], "revision": ref["revision"]})
                next_run = {**run, "after": deep_thaw(batch["next_after"])} if batch["has_more"] else {**run, "phase": "captures", "after": None}
            elif run["phase"] == "captures":
                batch = service._store.read_retained_history_page(source_families=("capture_artifacts",),
                    cut_project_commit=cut, after=run["after"], limit=page_size)
                selectors = list(batch["records"])
                next_run = {**run, "after": deep_thaw(batch["next_after"])} if batch["next_after"] is not None else {**run, "phase": "canonical", "after": 0}
            elif run["phase"] == "delta":
                batch = service._store.read_discovery_change_page(mission_id=service._mission_id,
                    after_project_commit=run["after"], cut_project_commit=cut, limit=page_size)
                selectors = [selector for entry in batch["entries"] for selector in entry["selectors"]]
                next_run = {**run, "after": batch["next_after"]} if batch["next_after"] is not None else {**run, "phase": "canonical", "after": 0}
            elif run["phase"] == "canonical":
                next_run = None
            else:
                raise ValueError("unknown internal feed phase")
            # Duplicate selectors within one changed-commit page need one exact
            # export. Different revisions never collapse into today's head.
            unique = {(item["source_family"], item["identity"], item.get("revision")): item for item in selectors}
            sources = []
            membership = []
            canonical_complete = None
            if run["phase"] == "canonical":
                previous = state.get("canonical")
                same_authority = previous is not None and previous["authority_digest"] == run["binding"]["canonical_authority_digest"]
                if same_authority and previous.get("recipe") == RECIPE:
                    canonical_complete = previous
                else:
                    authority, records = canonical_records(service, authority_digest=run["binding"]["canonical_authority_digest"])
                    # Re-extraction changes the derived recipe, not the exact
                    # record's original authenticated availability cut.
                    availability_binding = previous["availability_binding"] if same_authority else run["binding"]
                    if (_scope(service, service._store.read_observation_cut(
                            cut_project_commit=availability_binding["project_commit"])) != availability_binding
                        or availability_binding["canonical_authority_digest"] != run["binding"]["canonical_authority_digest"]
                        or availability_binding["project_commit"] > cut):
                        raise WorkspaceIntegrityError("canonical discovery availability binding changed")
                    after = run["after"]
                    if type(after) is not int or not 0 <= after <= len(records):
                        raise WorkspaceIntegrityError("canonical discovery feed cursor is invalid")
                    for record in records[after:after + page_size]:
                        source = source_from_canonical_record(service, record, authority=authority, binding=availability_binding)
                        sources.append(source)
                        membership.append({"operation": "set_source_current", "source_id": source["source_id"],
                            "project_commit": cut, "current": published_item(service, record, cut=cut, revision=None) is None})
                    if after + page_size < len(records):
                        next_run = {**run, "after": after + page_size}
                    else:
                        canonical_complete = {"authority_digest": run["binding"]["canonical_authority_digest"],
                            "availability_binding": availability_binding, "record_count": len(records), "recipe": RECIPE,
                            "source_ids": [source_identity(availability_binding, canonical_handle(run["binding"]["canonical_authority_digest"], r["family"], r["identity"])) for r in records]}
                        if previous is not None:
                            current_ids = set(canonical_complete["source_ids"])
                            membership.extend({"operation": "set_source_current", "source_id": source_id,
                                "project_commit": cut, "current": False} for source_id in previous["source_ids"]
                                if source_id not in current_ids)
            for selector in unique.values():
                source = source_from_selector(service, selector, cut=cut)
                if source is None:
                    continue
                sources.append(source)
                membership.append({"operation": "set_source_current", "source_id": source["source_id"],
                                   "project_commit": cut, "current": _current(service, source, cut)})
                publication = _published_claim_source(service, selector, source, cut=cut)
                if publication is not None:
                    projected, item = publication
                    sources.append(projected)
                    origin = item["origin_project_commit"]
                    membership.append({"operation": "set_source_current", "source_id": projected["source_id"],
                                       "project_commit": origin, "current": True})
                    selected = projected["metadata"]["canonical_record"]
                    predecessor = item["predecessor"]
                    if predecessor is not None:
                        if predecessor["revision"] == 0:
                            old_handle = canonical_handle(selected["authority_digest"], selected["family"], selected["identity"])
                        else:
                            old = published_item(service, selected, cut=origin, revision=predecessor["revision"])
                            if old is None or old["payload_sha256"] != predecessor["payload_sha256"]:
                                raise WorkspaceIntegrityError("published claim discovery predecessor differs")
                            old_handle = old["handle"]
                        # A fresh feed first ingests all owners, then the seed. The seed phase
                        # establishes its actual current standing when it first enters this index.
                        if predecessor["revision"] > 0 or run["phase"] == "delta":
                            membership.append({"operation": "set_source_current", "source_id": source_identity(observed, old_handle),
                                               "project_commit": origin, "current": False})
            if run["phase"] == "delta":
                for entry in batch["entries"]:
                    for selection in entry["membership"]:
                        for revision, current in ((selection["previous_revision"], False), (selection["revision"], True)):
                            if revision is None:
                                continue
                            handle = f"{selection['kind']}:{selection['identity']}@{revision}"
                            # Identity may belong to a different Mission. The
                            # exact read rejects it before an index mutation.
                            owner = _owner(service, selection["kind"], selection["identity"], revision, source_project_commit=cut)
                            if owner is not None:
                                membership.append({"operation": "set_source_current", "source_id": source_identity(observed, handle),
                                                   "project_commit": entry["project_commit"], "current": current})
        return state, (sources, membership, next_run, canonical_complete)

    return source_read("page_plan", plan)


def advance_feed(service: Any, *, state_path: Path, sink: Callable[[dict[str, Any]], Mapping[str, Any]],
                 page_size: int = 64, prepare_original: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
                 stop_requested: Callable[[], bool] = lambda: False,
                 upgrade_recipe_from: str | None = None, expected_index_id: str | None = None,
                 source_read: Callable[..., Any] = _read_once) -> dict[str, Any]:
    """Commit one resumable indexing page, never one scientific transaction.

    Stop between calls on SIGTERM/SIGINT. A failed/stopped call replays at most
    this page; the engine acknowledges idempotent source/current operations.
    The caller owns process signals, source runtime binding and complete-run
    progress logs. This function makes no query-time indexing side effect.
    """
    state_path = Path(state_path)
    if not state_path.is_absolute() or state_path.is_symlink() or type(page_size) is not int or not 1 <= page_size <= 1000:
        raise ValueError("feed requires an exact private absolute state path and page size 1..1000")
    from .prepared_discovery import PreparedDiscoveryReader
    prepared = isinstance(service, PreparedDiscoveryReader)
    with _state_lock(state_path):
        checkpoint = json.loads(state_path.read_text()) if state_path.exists() else None
        index_id = _ack(sink, {"operation": "status"}).get("index_id")
        if not isinstance(index_id, str) or not index_id:
            raise RuntimeError("discovery sink did not identify its index incarnation")
        if expected_index_id is not None and index_id != expected_index_id:
            raise ValueError("discovery sink differs from the operator's selected index")
        state, planned = _read_page_plan(service, checkpoint, index_id, page_size, prepared,
                                         upgrade_recipe_from, source_read)
        if planned is None:
            return {"state": "current", "complete": True, "source_binding": state["completed_binding"],
                    "sources_processed": state["sources_processed"], "pages_committed": state["pages_committed"]}
        sources, membership, next_run, canonical_complete = planned
        run = state["run"]
        cut = run["binding"]["project_commit"]
        identity = state["identity"]
        # Persist the selected source cut before the first effect, including
        # first-page lost replies. Later source changes cannot redefine a retry.
        _save(state_path, state)
        for source in sources:
            if stop_requested():
                raise FeedStopped("stopped before next source; resume this exact page")
            if prepare_original is not None and source["availability"] == "partial" and not source["passages"]:
                source = prepare_original(source)
            _ack(sink, {"operation": "ingest_source", "source": source}, index_id)
        for request in membership:
            if stop_requested():
                raise FeedStopped("stopped before next membership update; resume this exact page")
            _ack(sink, request, index_id)
        if next_run is None:
            _ack(sink, {"operation": "set_coverage", "scope": "internal:" + _digest(canonical_json_bytes(identity)),
                       "coverage": {"corpus": "internal", **run["binding"], "indexed_project_commit": cut,
                                    "source_security": "rechecked_by_core_on_every_read",
                                    "extraction_completeness": "per_source_qualified", "recipe": RECIPE,
                                    "included_source_families": (["authenticated_canonical_state_records"] if prepared else
                                        [*FAMILIES.values(), "authenticated_canonical_state_records"]),
                                    "canonical_coverage": "all_schema_owned_record_bodies_referenced_artifacts_not_expanded"}}, index_id)
            state["completed_binding"] = run["binding"]
            if canonical_complete is not None:
                state["canonical"] = canonical_complete
        state["run"] = next_run
        state["sources_processed"] += len(sources)
        state["pages_committed"] += 1
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        _save(state_path, state)
        return {"state": "complete" if next_run is None else "progress", "complete": next_run is None,
                "source_binding": run["binding"], "phase": run["phase"],
                "sources_in_page": len(sources), "sources_processed": state["sources_processed"],
                "pages_committed": state["pages_committed"], "next": next_run}


def main(argv: list[str] | None = None, *, source_read: Callable[..., Any] = _read_once) -> int:
    """Explicit admin feed; never launched by a search or Mission write."""
    import argparse
    from .release_native_runtime import release_native_environment

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("usage", "run"))
    parser.add_argument("--workspace-root", type=Path)
    parser.add_argument("--project-id")
    parser.add_argument("--mission-id")
    parser.add_argument("--source-mode", choices=("ordinary_read", "sealed_read", "prepared_read"))
    parser.add_argument("--canonical-root", type=Path)
    parser.add_argument("--admin-socket", type=Path)
    parser.add_argument("--expected-index-id", help="require this exact index before the first indexing effect")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--progress-log", type=Path)
    parser.add_argument("--page-size", type=int, default=64)
    parser.add_argument("--max-pages", type=int)
    parser.add_argument("--upgrade-recipe-from", choices=(LEGACY_RECIPE, PREVIOUS_RECIPE))
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    usage = {"tool": "research_core.discovery_feed", "source_reads": "authenticated Core readers; no writer",
             "index_effects": "source ingestion, current membership and completed-cut coverage through the separate admin socket",
             "commands": {"usage": "read this contract", "run": "resume one selected bootstrap or commit-incremental catch-up"},
             "required": ["workspace-root", "project-id", "mission-id", "source-mode", "admin-socket", "state", "progress-log"],
             "native_runtime": "The executing source release selects its installed native descriptor and qualified compatibility; canonical-root remains the independent scientific byte root. Uninstalled staging source retains its explicit admitted native binding.",
             "signals": "SIGINT/SIGTERM stop between acknowledged operations; durable exact page replays idempotently",
             "recovery": "rerun identical source/index/state binding; changed source incarnation or index identity refuses resume",
             "recipe_upgrade": "Select --upgrade-recipe-from with the exact completed prior recipe (" + LEGACY_RECIPE + " or " + PREVIOUS_RECIPE + "); retains checkpoint history, original sources/vectors and canonical availability cuts while resumably adding " + RECIPE + " projections. An unfinished prior feed must finish before transition.",
             "qualification": "signal latency and corpus-scale duration require actual staging evidence; this contract does not claim them"}
    if args.operation == "usage":
        print(json.dumps(usage, indent=2))
        return 0
    required = ("workspace_root", "project_id", "mission_id", "source_mode", "admin_socket", "state", "progress_log")
    if any(getattr(args, key) is None for key in required):
        parser.error("run requires " + ", ".join("--" + key.replace("_", "-") for key in required))
    if args.max_pages is not None and args.max_pages < 1:
        parser.error("--max-pages must be positive when explicitly selected")
    if any(not getattr(args, key).is_absolute() for key in ("workspace_root", "admin_socket", "state", "progress_log")):
        parser.error("all selected paths must be absolute")
    if args.source_mode in ("sealed_read", "prepared_read") and args.canonical_root is None:
        parser.error("sealed and prepared reads require the exact --canonical-root")
    if args.source_mode == "ordinary_read" and args.canonical_root is not None:
        parser.error("--canonical-root applies only to sealed or prepared reads")
    if args.source_mode == "prepared_read" and args.upgrade_recipe_from is not None:
        parser.error("a fresh prepared Mission has no earlier extraction recipe")
    with release_native_environment(REPO_ROOT):
        return _run(args, source_read=source_read)


def _run(args: Any, *, source_read: Callable[..., Any] = _read_once) -> int:
    """Keep installed compatibility bound for every source read in this run."""
    import signal
    import socket
    import sys
    from .mission_interface import MissionInterface

    _private_directory(args.progress_log.parent)
    stopped = False

    def stop(_signum: int, _frame: Any) -> None:
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if args.source_mode == "prepared_read":
        from .prepared_discovery import PreparedDiscoveryReader
        service = PreparedDiscoveryReader(args.workspace_root, args.project_id, args.mission_id,
                                          canonical_root=args.canonical_root)
    elif args.source_mode == "sealed_read":
        service = MissionInterface.open_sealed_read_only(args.workspace_root, args.project_id, args.mission_id,
                                                        canonical_repo_root=args.canonical_root)
    else:
        service = source_read("feed_open", MissionInterface.open, args.workspace_root, args.project_id, args.mission_id)
    log_fd = os.open(args.progress_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(log_fd, "a", encoding="utf-8") as log, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(str(args.admin_socket))
        with connection.makefile("rwb") as channel:
            sequence = 0

            def sink(request: dict[str, Any]) -> Mapping[str, Any]:
                nonlocal sequence
                sequence += 1
                request = {**request, "id": f"internal-feed-{os.getpid()}-{sequence}"}
                channel.write(canonical_json_bytes(request) + b"\n")
                channel.flush()
                response = json.loads(channel.readline())
                if response.get("id") != request["id"]:
                    raise RuntimeError("discovery sink response belongs to another operation")
                return response

            def prepare(source: dict[str, Any]) -> dict[str, Any]:
                result = _ack(sink, {"operation": "prepare_original", "source": source, "ocr": True})
                prepared = result["source"]
                if (prepared["source_id"] != source["source_id"] or prepared["original"] != source["original"]
                    or prepared["metadata"].get("source_handle") != source["metadata"]["source_handle"]):
                    raise RuntimeError("original extraction changed the source identity")
                return prepared

            def report(value: Mapping[str, Any]) -> None:
                event = {"timestamp": datetime.now(timezone.utc).isoformat(), **value}
                log.write(json.dumps(event, sort_keys=True) + "\n")
                log.flush()
                if args.format == "json":
                    print(json.dumps(event, sort_keys=True), flush=True)
                else:
                    print(f"{event.get('state')}: pages={event.get('pages_committed', '?')} sources={event.get('sources_processed', '?')}", flush=True)

            pages = 0
            try:
                while not stopped and (args.max_pages is None or pages < args.max_pages):
                    result = advance_feed(service, state_path=args.state, sink=sink, page_size=args.page_size,
                                          prepare_original=prepare, stop_requested=lambda: stopped,
                                          upgrade_recipe_from=args.upgrade_recipe_from,
                                          expected_index_id=args.expected_index_id, source_read=source_read)
                    pages += 1
                    report(result)
                    if result["complete"]:
                        return 0
                report({"state": "stopped" if stopped else "bounded_page_selection_complete", "complete": False})
                return 0
            except FeedStopped:
                report({"state": "stopped", "complete": False, "recovery": "resume the unchanged exact page"})
                return 0
            except Exception as exc:
                report({"state": "failed", "complete": False, "error_type": type(exc).__name__,
                        "recovery": "inspect retained source/index state; unacknowledged page remains unadvanced"})
                print(str(exc), file=sys.stderr)
                return 1


if __name__ == "__main__":
    raise SystemExit(main())
