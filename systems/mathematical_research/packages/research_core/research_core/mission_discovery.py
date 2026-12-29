"""Authenticated Core adapter for the derived Rust mathematical-source index.

The socket is a private installed binding, never a model-selected filesystem or
network location. The index supplies candidates; Core retains current scientific
source authority. This module neither indexes nor writes the scientific Store.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
from collections.abc import Generator, Mapping
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from .discovery_continuity import enrolled_lineage, index_scope, scientific_binding
from .operation_timing import operation_timing_stage
from .research_model import deep_thaw
from .workspace_store import RawCaptureArtifactUnavailableError, StaleCommandError, WorkspaceIntegrityError

MODES = frozenset({"discover", "discover_batch", "source_read", "discovery_status"})
_EXTERNAL_COLLECTIONS = {
    "shared-library": "RESEARCH_SHARED_LIBRARY_SOCKET",
    "mission-archive": "RESEARCH_ARCHIVE_SOCKET",
}
LEGACY_RANKING_PROFILE = "legacy_cosine_v1"
MAX_RESPONSE_BYTES = 64 * 1024 * 1024
READ_TIMEOUT = 600
# Joint ranking stays enabled. Each provenance pool contributes independently.
PREVIEW_CANDIDATES = 8


def _error(code: str, message: str) -> None:
    from .mission_interface import MissionInterfaceError
    raise MissionInterfaceError(code, message)


def normalize(selection: Mapping[str, Any]) -> dict[str, Any]:
    # Only a single reader can be signed. Delivery timing changes neither
    # the selected sources nor the identity of an older project cursor.
    if "collections" in selection:
        _error("research_discovery_request_invalid", "Use each group's single collection selection for continuation.")
    result = {k: deep_thaw(v) for k, v in selection.items() if k not in ("cursor", "delivery")}
    collection = result.get("collection", "project")
    if collection == "project":
        # Explicit default and older selections have the same signed cursor scope.
        result.pop("collection", None)
    elif collection not in _EXTERNAL_COLLECTIONS:
        _error("research_discovery_request_invalid", "Unknown mathematical Discovery collection.")
    if result["mode"] == "discover":
        result.setdefault("matching", "text")
        if "ranking_depth" in result and result["matching"] not in ("description", "combined"):
            _error("research_discovery_request_invalid", "ranking_depth requires matching=description or combined.")
        if result["matching"] == "text":
            result.setdefault("text_mode", "all")
            if "exclude" in result:
                result["exclude"] = sorted(set(result["exclude"]))
        elif any(key in result for key in ("text_mode", "exclude", "bibliography")):
            _error("research_discovery_request_invalid", "text_mode, exclude and bibliography require matching=text.")
        result.setdefault("revision_scope", "retained")
        default_corpora = ["external"] if collection in _EXTERNAL_COLLECTIONS else ["internal", "external"]
        result["corpora"] = sorted(set(result.get("corpora", default_corpora)))
        if collection in _EXTERNAL_COLLECTIONS and result["corpora"] != ["external"]:
            _error("research_discovery_request_invalid", "A separately enrolled collection accepts only external sources.")
        result.setdefault("page_size", 25)
        if "source_ids" in result:
            result["source_ids"] = sorted(set(result["source_ids"]))
    return result


def reader_path(external_collection: str | None) -> str:
    binding = _EXTERNAL_COLLECTIONS[external_collection] if external_collection else "RH_RESEARCH_DISCOVERY_SOCKET"
    value = os.environ.get(binding)
    if not value or not Path(value).is_absolute():
        _error("research_discovery_unavailable", "The local mathematical discovery reader is not configured.")
    return value


def wire_timing(collection: str | None):
    """Per-call elapsed times overlap when several readers answer together."""
    return operation_timing_stage({
        "shared-library": "read_discovery_library",
        "mission-archive": "read_discovery_archive",
    }.get(collection, "read_discovery_project"))


def _request(payload: Mapping[str, Any], *, source_read: bool = False,
             external_collection: str | None = None) -> dict[str, Any]:
    value = reader_path(external_collection)
    # The transport bounds malformed responses, not indexing work or useful CPU.
    # A page contains at most one rendered image. Large originals remain sources,
    # not an accidental all-library transfer in a model tool result.
    try:
        with wire_timing(external_collection), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(READ_TIMEOUT)
            connection.connect(value)
            connection.sendall(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n")
            with connection.makefile("rb") as stream:
                raw = stream.readline(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES or not raw.endswith(b"\n"):
            raise ValueError("invalid response extent")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("invalid response object")
    except (OSError, ValueError, UnicodeError) as exc:
        _error("research_discovery_unavailable", "The configured local discovery reader did not return a complete valid response.")
    return checked_reply(result, source_read=source_read)


def checked_reply(result: dict[str, Any], *, source_read: bool = False) -> dict[str, Any]:
    if result.get("status") != "ok":
        error = result.get("error", {})
        code = error.get("code", "reader_unavailable") if isinstance(error, dict) else "reader_unavailable"
        if not isinstance(code, str) or re.fullmatch(r"[a-z0-9_]{1,80}", code) is None:
            code = "reader_unavailable"
        if code in {"index_identity_mismatch", "snapshot_unavailable", "ranking_profile_mismatch"}:
            _error("research_read_cursor_invalid", "The selected discovery index, generation or ranking profile is no longer available.")
        if code in {"invalid_request", "invalid_query"}:
            _error("research_discovery_request_invalid", "The local reader rejected the search expression or text filters; check the declared query syntax.")
        if code == "embedding_pressure_deferred":
            _error(code, "Vector search is temporarily yielding GPU capacity. Text search remains available; no fallback or automatic retry was performed.")
        if source_read and code in {"source_not_found", "source_unavailable", "source_root_unavailable", "page_render_unavailable"}:
            return {"status": "unavailable", "reason": code}
        _error("research_discovery_unavailable", "Local mathematical discovery is unavailable (" + code + "); no alternative provider was used.")
    return result


def _completed_editions(declarations: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """A publication is a reader boundary, never a grant on its originating Store."""
    editions = {}
    for entry in declarations:
        name = entry.get("edition")
        count = entry.get("total_sources")
        if (entry.get("corpus") != "external" or entry.get("archive_schema") != "apeiros.scientific_edition.v1"
            or not isinstance(name, str) or not name or ":" in name or name in editions
            or entry.get("scope") != "mission-archive:" + name
            or not all(isinstance(entry.get(k), str) and entry[k] for k in
                       ("project", "mission", "citation", "projection", "root"))
            or not re.fullmatch("[0-9a-f]{64}", entry["root"])
            or type(entry.get("cut")) is not int or entry["cut"] < 0
            or entry.get("scientific_authority") is not False
            or entry.get("status") != "complete" or type(count) is not int or count < 1
            or entry.get("completed_sources") != count or not isinstance(entry.get("input_sha256"), dict)):
            raise WorkspaceIntegrityError("Discovery archive coverage is incomplete or identifies a different collection")
        editions[name] = entry
    if not editions:
        _error("research_discovery_unavailable", "The archive reader has no completed scientific edition.")
    return editions


def _validate_edition_source(source: Mapping[str, Any], editions: Mapping[str, Any]) -> None:
    metadata = source.get("metadata", {})
    original = source.get("original", {})
    name = metadata.get("edition")
    declaration = editions.get(name) if isinstance(name, str) else None
    if (not declaration or not source.get("source_id", "").startswith("archive:" + name + ":")
        or metadata.get("untrusted") is not True or metadata.get("scientific_authority") is not False
        or any(metadata.get(k) != declaration[k] for k in
               ("archive_schema", "project", "mission", "cut", "root", "citation", "projection"))
        or type(metadata.get("passage_count")) is not int or metadata["passage_count"] < 1
        or original.get("kind") != "dataset" or not isinstance(original.get("dataset_revision"), str)
        or not re.fullmatch("[0-9a-f]{64}", original["dataset_revision"])
        or declaration["input_sha256"].get(original.get("archive")) != original["dataset_revision"]):
        raise WorkspaceIntegrityError("Discovery archive source differs from its published edition")


def _external_library_request(payload: Mapping[str, Any], *, external_collection: str,
                              source_read: bool = False, cache: dict | None = None) -> dict[str, Any]:
    """Use only the selected external collection, with no fallback to another reader."""
    operation = payload["operation"]
    if operation not in {"status", "search", "read", "render_page"}:
        raise ValueError("unsupported external library read")
    if operation in {"search", "status"}:
        payload = {**payload, "corpora": ["external"]}
    result = _request(payload, source_read=source_read, external_collection=external_collection)
    return _external_reply(result, operation, external_collection, cache)


def _edition_status(result: dict[str, Any]) -> dict[str, Any]:
    return _request({"operation": "status", "index_id": result["index_id"], "snapshot": result["snapshot"],
                     "corpora": ["external"]}, external_collection="mission-archive")


def _external_reply(result: dict[str, Any], operation: str, external_collection: str,
                    cache: dict | None, *, edition_status: dict | None = None) -> dict[str, Any]:
    denied = {"status": "unavailable", "reason": "source_not_available_to_this_reader"}
    if result.get("status") == "unavailable":
        # A supplied handle must not distinguish an absent item from a private one.
        return denied if operation == "read" else result
    if operation in {"read", "render_page"} and result.get("source", {}).get("corpus") != "external":
        return denied

    coverage = result.get("coverage", [])
    declarations = coverage.get("declared_inputs", []) if isinstance(coverage, dict) else coverage
    if any(entry.get("corpus") != "external" for entry in declarations):
        raise WorkspaceIntegrityError("shared library returned coverage outside its external selection")
    editions = None
    if external_collection == "mission-archive":
        index, snapshot = result["index_id"], result["snapshot"]
        key = ("published_editions", index, snapshot)
        if operation == "read":
            # Exact passage responses lack coverage. Fetch it for this same snapshot
            # once, including when a directly supplied handle bypasses search.
            editions = cache.get(key) if cache is not None else None
            if editions is None:
                status = _edition_status(result) if edition_status is None else edition_status
                if (status.get("index_id"), status.get("snapshot")) != (index, snapshot):
                    raise WorkspaceIntegrityError("Discovery archive changed during exact read")
                declarations = status.get("coverage", [])
        if editions is None:
            editions = _completed_editions(declarations)
            if cache is not None:
                cache[key] = editions
    if operation == "status":
        return result
    records = result["items"] if operation == "search" else [result]
    for lead in records:
        for entry in (lead, *lead.get("work_matches", [])):
            if entry.get("source", {}).get("corpus") != "external" or "occurrences" in entry:
                raise WorkspaceIntegrityError("shared library returned a hit outside its external selection")
            if editions is not None:
                _validate_edition_source(entry["source"], editions)
    return result


def _strategy_before_metrics(service: Any, source: Mapping[str, Any], item: Mapping[str, Any],
                             cut: int, digest: str) -> bool:
    """Verify the one earlier Mission-wide Strategy projection still held by Discovery."""
    from .discovery_feed import _scope, source_identity
    from .json_support import canonical_json_bytes, loads_strict_json

    metadata = source["metadata"]
    handle = metadata["source_handle"]
    kind, identity, revision = service._parse_retrieval_id(handle)
    if (kind != "strategy" or revision is None or item["id"] != handle
            or metadata.get("owner_handle") != handle or metadata.get("source_family") != "strategies"
            or source.get("version") != str(revision) or source["original"].get("locator") != handle
            or metadata.get("discovery_extraction") != {
                "recipe": "core-authorized-linked-semantic-units-v3", "complete": True,
                "source_projection_sha256": digest}):
        return False
    # _exact_read authenticated the body at this cut. Bind the old extraction
    # to its exact revision and origin without a second scientific body read.
    selected = service._store.read_indexed_observation_reference(
        mission_id=service._mission_id, kind=kind, identity=identity,
        revision=revision, source_project_commit=cut)
    if (selected is None or selected[0]["payload_sha256"] != metadata.get("payload_sha256")
            or selected[1] != source["source_commit"]):
        return False
    origin = _scope(service, service._store.read_observation_cut(cut_project_commit=selected[1]))
    if (metadata.get("source_binding") != scientific_binding(origin)
            or source.get("source_id") != source_identity(origin, handle)
            or source.get("work_id") != source_identity(origin, handle, work=True)):
        return False
    # Reconstruct from Core's own rendering, never from text supplied by the
    # reader. The older projection contains every bet and formal request.
    document = loads_strict_json(item["readable_content"])
    if "portfolio_metrics" not in document:
        return False
    del document["portfolio_metrics"]
    return hashlib.sha256(canonical_json_bytes(document)).hexdigest() == digest


def _transport_authorized(service: Any, source: Mapping[str, Any], cut: int) -> bool:
    """The first artifact anchors the view. It cannot authorize the other inputs."""
    from .discovery_feed import source_identity
    from .json_support import canonical_json_bytes

    metadata = source["metadata"]
    transport = metadata.get("capture_transport")
    if (not isinstance(transport, Mapping) or transport.get("recipe") != "capture-transport-structure-v1"
            or transport.get("profile") not in ("manifest_only", "structured_json")
            or metadata.get("source_family") != "capture_transport" or metadata.get("canonical_record") is not None):
        raise WorkspaceIntegrityError("unrecognized derived capture representation")
    members = transport.get("members")
    manifest = transport["profile"] == "manifest_only"
    if not isinstance(members, (list, tuple)) or not 1 <= len(members) - int(manifest) <= 128:
        raise WorkspaceIntegrityError("derived capture member extent is invalid")
    digest = hashlib.sha256(canonical_json_bytes([transport["recipe"], members])).hexdigest()
    if source.get("source_id") != "internal-capture-transport-" + digest:
        raise WorkspaceIntegrityError("derived capture membership differs from its identity")
    binding = {"project_id": service.project_id, "mission_id": service._mission_id,
               "root_identity": metadata["root_identity"]}
    capture = None
    seen = set()
    for index, member in enumerate(members):
        role = "manifest" if manifest and index == len(members) - 1 else "encoded_part"
        if (not isinstance(member, Mapping) or member.get("role") != role
                or not isinstance(member.get("handle"), str)
                or not member["handle"].startswith("capture-artifact:")):
            raise WorkspaceIntegrityError("invalid derived capture contributor")
        handle = member["handle"]
        identity = handle.removeprefix("capture-artifact:")
        capture_id, _, ordinal = identity.rpartition("#")
        if (not capture_id or not re.fullmatch(r"0|[1-9][0-9]{0,18}", ordinal)
                or handle in seen or member.get("source_id") != source_identity(binding, handle)):
            raise WorkspaceIntegrityError("invalid or repeated derived capture identity")
        seen.add(handle)
        if index == 0:
            capture = capture_id
            if (handle != metadata["source_handle"] or handle != metadata.get("capture_handle")
                    or handle != source["original"].get("locator")
                    or member.get("sha256") != source["original"]["sha256"]):
                raise WorkspaceIntegrityError("derived capture anchor changed")
        elif capture_id != capture:
            raise WorkspaceIntegrityError("derived capture crosses a capture boundary")
        retained = service._store.read_retained_history_record(
            source_family="capture_artifacts", identity=identity, revision=None, cut_project_commit=cut)
        if retained is None:
            return False
        bound = service._store.read_raw_capture_artifact_binding(
            cas=service._cas, mission_id=service._mission_id, capture_id=capture_id, artifact_ordinal=int(ordinal))
        if (retained["project_commit"] != source["source_commit"]
                or bound["blob_sha256"] != member.get("sha256")):
            raise WorkspaceIntegrityError("derived capture differs from its committed inputs")
    return True


def _source_authorized(service: Any, source: Mapping[str, Any], cut: int, *, current: bool = False,
                       canonical_cache: dict[str, Any] | None = None) -> bool:
    """Recheck live source custody before exposing any cached internal body."""
    if source.get("corpus") == "external":
        return True
    if source.get("corpus") != "internal" or source.get("mission_id") != service._mission_id:
        return False
    metadata = source.get("metadata", {})
    if not isinstance(metadata, Mapping) or metadata.get("project_id") != service.project_id:
        return False
    observed = service._store.read_observation_cut()
    if metadata.get("root_identity") != index_scope(service, observed)["root_identity"]:
        return False
    source_commit = source.get("source_commit")
    if type(source_commit) is not int or not 0 <= source_commit <= cut:
        return False
    if enrolled_lineage(service, observed["root_identity"]) is not None:
        key = ("discovery_transfer_origin", source_commit)
        cache = canonical_cache if canonical_cache is not None else {}
        if key not in cache:
            raw = service._store.read_observation_cut(cut_project_commit=source_commit)
            cache[key] = {**raw, **scientific_binding(index_scope(service, raw))}
        origin = cache[key]
        declared = metadata.get("source_binding", {})
        if (declared.get("project_id") != service.project_id or declared.get("mission_id") != service._mission_id
                or any(declared.get(key) != origin[key] for key in
                       ("root_identity", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest"))):
            raise WorkspaceIntegrityError("discovery source differs from its authenticated transfer history")
    handle = metadata.get("source_handle")
    if not isinstance(handle, str):
        raise WorkspaceIntegrityError("internal discovery source lacks its exact scientific handle")
    from .prepared_discovery import PreparedDiscoveryReader
    if isinstance(service, PreparedDiscoveryReader):
        seed = metadata.get("canonical_record")
        if not (handle.startswith("canonical:") and isinstance(seed, Mapping) and "revision" not in seed):
            return False
    original = source.get("original", {})
    expected_digest = original.get("sha256") if isinstance(original, Mapping) else None
    if not isinstance(expected_digest, str) or re.fullmatch(r"[0-9a-f]{64}", expected_digest) is None:
        raise WorkspaceIntegrityError("internal discovery source lacks its original digest")
    from .mission_retrieval import _exact_read, _owner
    try:
        if ("capture_transport" in metadata or metadata.get("source_family") == "capture_transport"
                or str(source.get("source_id", "")).startswith("internal-capture-transport-")):
            return _transport_authorized(service, source, cut)
        if handle.startswith("canonical:") or metadata.get("canonical_record") is not None:
            from .discovery_semantic import canonical_source_document, published_item
            if canonical_source_document(service, source, cut=cut, cache=canonical_cache) is None:
                return False
            if current:
                selected = metadata["canonical_record"]
                head = published_item(service, selected, cut=cut, revision=None, cache=canonical_cache)
                return (0 if head is None else head["revision"]) == selected.get("revision", 0)
            return True
        if handle.startswith("capture-artifact:"):
            identity = handle.removeprefix("capture-artifact:")
            capture_id, separator, ordinal_text = identity.rpartition("#")
            if not separator or not ordinal_text.isdigit():
                raise WorkspaceIntegrityError("internal discovery capture handle is invalid")
            retained = service._store.read_retained_history_record(
                source_family="capture_artifacts", identity=identity, revision=None,
                cut_project_commit=cut,
            )
            if retained is None:
                return False
            bound = service._store.read_raw_capture_artifact_binding(
                cas=service._cas, mission_id=service._mission_id,
                capture_id=capture_id, artifact_ordinal=int(ordinal_text),
            )
            if bound["blob_sha256"] != expected_digest:
                raise WorkspaceIntegrityError("derived discovery source differs from committed Capture bytes")
            return True
        # Many matches can come from one large Strategy. Reuse only a verified
        # source descriptor within this single held read. Current standing and
        # all passage-specific qualifications still apply to each occurrence.
        strategy_key = None
        if canonical_cache is not None and handle.startswith("strategy:"):
            from .json_support import canonical_json_bytes
            strategy_key = ("strategy_projection", cut, hashlib.sha256(canonical_json_bytes(source)).digest())
        if strategy_key is None or canonical_cache is None or strategy_key not in canonical_cache:
            item = _exact_read(service, handle, source_project_commit=cut, include_publication_standing=False)
            if item.get("status") != "readable":
                return False
            if handle.startswith(("candidate:", "evidence:", "strategy:")) and item["id"] != handle:
                raise WorkspaceIntegrityError("internal discovery working record lacks its exact revision")
            actual = hashlib.sha256(item["readable_content"].encode("utf-8")).hexdigest()
            if actual != expected_digest and not (handle.startswith("strategy:") and
                    _strategy_before_metrics(service, source, item, cut, expected_digest)):
                raise WorkspaceIntegrityError("derived discovery projection differs from its exact scientific source")
            if strategy_key is not None and canonical_cache is not None:
                canonical_cache[strategy_key] = True
        if current:
            kind, identity, revision = service._parse_retrieval_id(handle)
            head = _owner(service, kind, identity, None, source_project_commit=cut)
            return head is not None and int(head["reference"]["revision"]) == revision
        return True
    except (RawCaptureArtifactUnavailableError, StaleCommandError, LookupError):
        return False


def _reader_links(item: dict[str, Any], purpose: str, *, external_collection: str | None = None) -> None:
    """Expose callable Core selections, not the private engine's wire commands."""
    def selection(handle: str) -> dict[str, str]:
        return {"mode": "source_read", "purpose": purpose, "handle": handle,
                **({"collection": external_collection} if external_collection else {})}

    if isinstance(item.get("handle"), str):
        item["read"] = selection(item["handle"])
        metadata = item.get("source", {}).get("metadata", {})
        if external_collection == "mission-archive":
            # A search can land in the middle of a long working document. Expose
            # direct navigation around the whole delivered window, not just its hit.
            prefix, _, suffix = item["handle"].rpartition(":")
            count = metadata["passage_count"]
            if not suffix.isdecimal() or int(suffix) >= count:
                raise WorkspaceIntegrityError("Discovery archive passage is outside the selected document")
            ordinal = int(suffix)
            window = [ordinal, *(p["ordinal"] for p in item.get("passages", []))]
            if not all(type(n) is int and 0 <= n < count for n in window):
                raise WorkspaceIntegrityError("Discovery archive neighbors differ from the document extent")
            item["passage_navigation"] = {key: selection(f"{prefix}:{n}") for key, n in (
                ("first", 0), ("previous", min(window) - 1), ("next", max(window) + 1), ("last", count - 1)
            ) if 0 <= n < count and n not in window}
        if item.get("source", {}).get("corpus") == "internal" and metadata.get("canonical_record"):
            item["complete_record_read"] = {**selection(item["handle"]), "representation": "original_info"}
        elif item.get("source", {}).get("corpus") == "internal" and metadata.get("owner_handle"):
            item["complete_record_read"] = {"mode": "read", "purpose": purpose, "ids": [metadata["owner_handle"]]}
    for context in item.get("owner_context_reads", []):
        if isinstance(context, dict) and isinstance(context.get("handle"), str):
            context["read"] = selection(context["handle"])
    for basis in item.get("match_basis", []):
        if not isinstance(basis, dict):
            continue
        for field in ("retrieved_passages", "representations", "scored_representations"):
            for representation in basis.get(field, []):
                if isinstance(representation, dict) and isinstance(representation.get("handle"), str):
                    representation["read"] = selection(representation["handle"])
    for notice in item.get("known_notices", []):
        if not isinstance(notice, dict):
            continue
        resolution = notice.get("target_resolution")
        if not isinstance(resolution, dict) or resolution.get("state") != "indexed":
            continue
        target = resolution.get("read")
        if isinstance(target, dict) and isinstance(target.get("handle"), str):
            resolution["read"] = selection(target["handle"])


def _trust_class(source: Mapping[str, Any]) -> str:
    if source.get("corpus") != "internal":
        return "untrusted_source_material"
    metadata = source.get("metadata", {})
    if metadata.get("canonical_record"):
        return "authenticated_canonical_record"
    return "semantic_owner_projection" if metadata.get("owner_handle") else "untrusted_source_material"


def _archive_link_headers(cache: dict, pending: dict[tuple[str, int], dict[str, None]]) -> None:
    """Check the selected passage and edition of each destination without opening its own link graph."""
    for (index_id, snapshot), unique in pending.items():
        handles = list(unique)
        binding = {"index_id": index_id, "snapshot": snapshot}
        editions_key = ("published_editions", index_id, snapshot)
        if editions_key not in cache:
            # A notice may have been observed later than the retrieved revision.
            status = _external_library_request({"operation": "status", **binding},
                                               external_collection="mission-archive", cache=cache)
            if any(status.get(k) != v for k, v in binding.items()):
                raise WorkspaceIntegrityError("Discovery archive changed during link validation")
        response = _request({"operation": "external_source_headers", **binding, "handles": handles},
                            external_collection="mission-archive")
        items = response.get("items")
        if (any(response.get(k) != v for k, v in binding.items())
            or not isinstance(items, list) or len(items) != len(handles)):
            raise WorkspaceIntegrityError("Discovery archive link coverage differs from the requested records")
        for handle, header in zip(handles, items, strict=True):
            if not isinstance(header, dict) or header.get("handle") != handle or "source" not in header:
                raise WorkspaceIntegrityError("Discovery archive returned a different link destination")
            source = header["source"]
            if source is not None:
                if not isinstance(source, dict) or source.get("corpus") != "external":
                    raise WorkspaceIntegrityError("Discovery archive link exceeds its external selection")
                _validate_edition_source(source, cache[editions_key])
            cache[("notice_target", "mission-archive", index_id, snapshot, handle)] = (
                None if source is None else source["source_id"])


def _authorize_notice_targets(service: Any, item: dict[str, Any], *, cut: int, cache: dict,
                              external_collection: str | None) -> None:
    """A relation on a visible source does not itself authorize the linked source."""
    pending: dict[tuple[str, int], dict[str, None]] = {}
    checked = []
    for notice in item.get("known_notices", []):
        resolution = notice.get("target_resolution")
        if not isinstance(resolution, dict) or resolution.get("state") != "indexed":
            if external_collection:
                notice.pop("target_resolution", None)
            continue
        handle = resolution.get("read", {}).get("handle")
        index_id = resolution.get("observed_index_id") or item.get("index_id") or item.get("read", {}).get("index_id")
        snapshot = resolution.get("observed_generation")
        if not isinstance(handle, str) or not isinstance(index_id, str) or type(snapshot) is not int:
            notice.pop("target_resolution")
            continue
        key = ("notice_target", external_collection, index_id, snapshot, handle)
        checked.append((notice, key))
        if key in cache:
            continue
        if external_collection == "mission-archive":
            pending.setdefault((index_id, snapshot), {})[handle] = None
        else:
            request = {"operation": "read", "handle": handle, "index_id": index_id, "snapshot": snapshot}
            target = (_external_library_request(request, source_read=True, external_collection=external_collection, cache=cache)
                      if external_collection else _request(request, source_read=True, external_collection=None))
            source = target.get("source", {})
            visible = (target.get("status") == "ok" and (not external_collection or source.get("corpus") == "external")
                       and _source_authorized(service, source, cut, canonical_cache=cache))
            cache[key] = source.get("source_id") if visible else None
    _archive_link_headers(cache, pending)
    for notice, key in checked:
        if not cache[key] or cache[key] != notice.get("target_source_id"):
            notice.pop("target_resolution")


def _qualify_source(service: Any, item: dict[str, Any], *, cut: int, purpose: str, cache: dict,
                    external_collection: str | None = None, known_current: bool = False) -> None:
    """Keep exact scientific bytes distinct from the standing of that revision at the selected cut."""
    source = item["source"]
    item["trust_class"] = _trust_class(source)
    _authorize_notice_targets(service, item, cut=cut, cache=cache, external_collection=external_collection)
    _reader_links(item, purpose, external_collection=external_collection)
    item.pop("canonical_standing", None)
    item.pop("qualified_item_read", None)
    item.pop("admission_qualifications", None)
    item.pop("reviewed_proof_criterion", None)
    for field in ("newer_revision", "linked_repair_candidates", "linked_complete_target_successors"):
        item.pop(field, None)
    if source.get("corpus") != "internal":
        return
    metadata = source["metadata"]
    selected = metadata.get("canonical_record")
    if selected is None and metadata["source_handle"].startswith(("candidate:", "evidence:")):
        from .mission_retrieval import working_record_navigation
        item.update(working_record_navigation(service, metadata["source_handle"], cut=cut, cache=cache,
                                              known_current=known_current))
    if selected is None and metadata.get("source_family") == "evidence":
        from .intermediate_admission import published_claim_prefix
        prefix = "evidence:" + published_claim_prefix(service._mission_id)
        handle = metadata["source_handle"]
        if handle.startswith(prefix):
            identity, separator, revision = handle[len(prefix):].rpartition("@")
            if not separator or not revision.isdigit():
                raise WorkspaceIntegrityError("invalid published Evidence discovery handle")
            selected = {"family": "claims", "identity": identity, "revision": int(revision)}
    if not selected:
        return
    from .canonical_items import proof_criterion_for_subject
    from .discovery_semantic import published_item
    criterion = proof_criterion_for_subject(
        service, family=selected["family"], identity=selected["identity"], cut=cut, cache=cache)
    if criterion is not None:
        # The indexed passage and original_info must retain the exact source bytes.
        # The separately reviewed sufficient premises have their own standing.
        conflicts = criterion["premise_conflicts"]
        item["reviewed_proof_criterion"] = {
            "project_commit_cut": cut,
            "status": ("reviewed_criterion_premises_require_reconciliation" if conflicts else
                       "reviewed_sufficient_route_applies"),
            "release_scope": ("This source records the release proof route. The separate reviewed criterion "
                              "describes sufficient premises within its stated qualifications."),
            "exact_statement": criterion["exact_statement"],
            "premise_conflicts": deep_thaw(conflicts),
            "decision_ref": deep_thaw(criterion["decision_ref"]),
            **{field: deep_thaw(criterion[field]) for field in
               ("review_limitations", "review_non_inferences", "decision_limitations", "decision_non_inferences")
               if criterion.get(field)},
            "read": {"mode": "read", "purpose": purpose, "ids": [criterion["handle"]]},
            "subject_read": {"mode": "read", "purpose": purpose,
                            "ids": [f"canonical:{selected['family']}/{selected['identity']}"]},
        }
    revision = selected.get("revision", 0)
    if revision:
        exact = published_item(service, selected, cut=cut, revision=revision, cache=cache)
        if exact is None:
            raise WorkspaceIntegrityError("published claim could not be read at the discovery cut")
        item["qualified_item_read"] = {"mode": "read", "purpose": purpose, "ids": [exact["handle"]]}
        qualifications = {field: deep_thaw(exact[field]) for field in
                          ("review_limitations", "review_non_inferences", "decision_limitations", "decision_non_inferences")
                          if exact.get(field)}
        if qualifications:
            item["admission_qualifications"] = qualifications
    head = published_item(service, selected, cut=cut, revision=None, cache=cache)
    if head is not None and head["revision"] != revision:
        item["canonical_standing"] = {
            "status": "superseded", "project_commit_cut": cut,
            "current_read": {"mode": "read", "purpose": purpose, "ids": [head["handle"]]},
        }
    elif selected["family"] == "claims":
        from .canonical_items import canonical_premise_conflicts
        conflicts = canonical_premise_conflicts(service, identity=selected["identity"], cut=cut,
                                               revision=revision, cache=cache)
        if conflicts:
            item["canonical_standing"] = {"status": "premises_require_reconciliation",
                                         "project_commit_cut": cut, "conflicts": deep_thaw(conflicts)}


def _authorized_hit(service: Any, item: dict[str, Any], *, cut: int, current: bool,
                    purpose: str, canonical_cache: dict[str, Any], external_collection: str | None = None) -> dict[str, Any] | None:
    """Authorize every exact occurrence before exposing a grouped lead.

    Children omit the shared text only when its verified digest agrees. A denied
    representative is replaced by an authorized occurrence; none of its source,
    notices, links or match-basis handles survives that replacement.
    """
    if "work_matches" in item or "source_work_group" in item:
        return _authorized_work_hit(service, item, cut=cut, current=current,
                                    purpose=purpose, canonical_cache=canonical_cache, external_collection=external_collection)
    occurrences = item.get("occurrences")
    if occurrences is None:
        if not _source_authorized(service, item["source"], cut, current=current, canonical_cache=canonical_cache):
            return None
        _qualify_source(service, item, cut=cut, purpose=purpose, cache=canonical_cache,
                        external_collection=external_collection, known_current=current)
        return item
    if not isinstance(occurrences, list) or not occurrences:
        raise WorkspaceIntegrityError("discovery occurrence group is empty or malformed")
    passage = item.get("passage", {})
    text = passage.get("text")
    if not isinstance(text, str):
        raise WorkspaceIntegrityError("discovery occurrence group lacks shared exact text")
    shared_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if passage.get("text_sha256") != shared_digest:
        raise WorkspaceIntegrityError("discovery occurrence group text digest differs")
    candidates = [{key: value for key, value in item.items() if key != "occurrences"}, *occurrences]
    authorized = []
    seen = set()
    for occurrence in candidates:
        if not isinstance(occurrence, dict) or "occurrences" in occurrence:
            raise WorkspaceIntegrityError("discovery occurrence is malformed or nested")
        body = occurrence.get("passage", {})
        if (body.get("text_sha256") != shared_digest
            or ("text" in body and body["text"] != text)):
            raise WorkspaceIntegrityError("discovery occurrence text differs from its group")
        if not _source_authorized(service, occurrence["source"], cut, current=current, canonical_cache=canonical_cache):
            continue
        handle = occurrence.get("handle")
        if not isinstance(handle, str):
            raise WorkspaceIntegrityError("discovery occurrence lacks its exact read handle")
        if handle in seen:
            continue
        seen.add(handle)
        occurrence = deep_thaw(occurrence)
        _qualify_source(service, occurrence, cut=cut, purpose=purpose, cache=canonical_cache, known_current=current)
        occurrence["passage"].pop("text", None)
        authorized.append(occurrence)
    if not authorized:
        return None
    representative = deep_thaw(authorized[0])
    representative["passage"]["text"] = text
    representative["occurrences"] = authorized
    # Recompute the only group metadata after authority filtering. A count from
    # the index must not reveal hidden occurrences or survive source promotion.
    representative["occurrence_group"] = {"kind": "same_work_exact_internal_text",
        "text_sha256": shared_digest, "visible_occurrences": len(authorized),
        "meaning": "Exact repeated text within one logical work; each occurrence retains independent source authority and context."}
    for occurrence in authorized:
        occurrence.pop("occurrence_group", None)
    return representative


def _authorized_work_hit(service: Any, item: dict[str, Any], *, cut: int, current: bool,
                         purpose: str, canonical_cache: dict[str, Any], external_collection: str | None = None) -> dict[str, Any] | None:
    """Keep distinct results of one recorded external work independently bound.

    These members do not share mathematical text. Never copy a denied leader's
    text, notices, provenance or count into a surviving member. Omitted member
    text remains an explicit exact-read dependency if it becomes the leader.
    """
    group, members = item.get("source_work_group"), item.get("work_matches")
    if (not isinstance(group, dict) or group.get("kind") != "recorded_external_work"
        or not isinstance(group.get("work_id"), str) or not group["work_id"]
        or not isinstance(members, list) or "occurrences" in item):
        raise WorkspaceIntegrityError("discovery recorded-work group is malformed")
    candidates = [{key: value for key, value in item.items()
                   if key not in {"source_work_group", "work_matches"}}, *members]
    authorized, seen = [], set()
    for candidate in candidates:
        if (not isinstance(candidate, dict)
            or any(key in candidate for key in ("source_work_group", "work_matches", "occurrences"))
            or not isinstance(candidate.get("source"), dict)
            or candidate["source"].get("corpus") != "external"
            or candidate["source"].get("work_id") != group["work_id"]
            or not isinstance(candidate.get("handle"), str)):
            raise WorkspaceIntegrityError("discovery recorded-work member differs from its exact work")
        passage = candidate.get("passage")
        if (not isinstance(passage, dict) or (not isinstance(passage.get("text"), str)
            and passage.get("text_omitted") != "read_exact_passage")):
            raise WorkspaceIntegrityError("discovery recorded-work member lacks text or exact-read dependency")
        allowed = _authorized_hit(service, deep_thaw(candidate), cut=cut, current=current,
                                  purpose=purpose, canonical_cache=canonical_cache, external_collection=external_collection)
        if allowed is not None and allowed["handle"] not in seen:
            authorized.append(allowed)
            seen.add(allowed["handle"])
    if not authorized:
        return None
    representative = authorized[0]
    representative["work_matches"] = authorized[1:]
    representative["source_work_group"] = {"kind": "recorded_external_work",
        "work_id": representative["source"]["work_id"], "matched_units": len(authorized),
        "meaning": "Distinct mathematical results from this recorded work; not identical statements or a mathematical equivalence"}
    return representative


def _compact_coverage(coverage: Mapping[str, Any]) -> dict[str, Any]:
    """Factor repeated declaration metadata without dropping qualifications.

    Groups retain declaration order within each corpus. Each exact declaration
    is reconstructed by combining its group's shared fields with its own fields;
    counts are never added across potentially overlapping acquisition runs.
    Full status continues to return the original declaration objects.
    """
    result = dict(coverage)
    # Only Core issues bound selections. Transport declarations, including
    # arbitrary metadata on a source, cannot authorize a later search or
    # describe delivery by the Host. Do not project a conflicting envelope.
    if result.keys() & {"resume", "continue_request", "method_state", "page_delivery",
                        "open_discovery", "continuation_retention", "earlier_pending",
                        "fresh_search_required", "fresh_search", "all_responded"}:
        raise WorkspaceIntegrityError("Discovery reader attempted to set an owner delivery field")
    declarations = result.pop("declared_inputs", [])
    groups: dict[str, list[dict[str, Any]]] = {}
    for declaration in declarations:
        if not isinstance(declaration, dict) or not isinstance(declaration.get("corpus"), str):
            raise WorkspaceIntegrityError("discovery coverage declaration lacks its corpus")
        groups.setdefault(declaration["corpus"], []).append(declaration)
    compact = []
    for corpus, entries in groups.items():
        shared = {key: value for key, value in entries[0].items()
                  if all(key in entry and entry[key] == value for entry in entries[1:])}
        compact.append({"corpus": corpus, "shared": shared,
                        "declarations": [{key: value for key, value in entry.items() if key not in shared}
                                         for entry in entries]})
    result["declared_input_groups"] = compact
    result["declaration_format"] = "Each declaration inherits its group's shared fields; overlapping declaration counts must not be summed."
    return result


def _compact_source_context(item: dict[str, Any]) -> None:
    """Keep the selected passage once and all distinct neighboring passages."""
    if "passages" not in item:
        return
    selected = item.get("passage")
    item["context_passages"] = [passage for passage in item.pop("passages") if passage != selected]


def page_delivery(result: dict, *, pending: int = 0, unbound: int = 0, later: int = 0) -> dict:
    """Separate the answer the caller has from the work still missing.

    A pinned page may join an existing order or need computation on resume.
    This reports delivery of the requested pages, never availability of a
    cached order, scientific completeness or the absence of a theorem.
    """
    hits = len(result["items"])
    result["coverage"] = {"page_delivery": {
        "state": "pending" if pending else "incomplete" if unbound else "delivered" if hits else "empty",
        "visible_hits": hits, "pending_pages": pending, "unbound_pages": unbound, "later_pages": later,
    }, **result["coverage"]}
    return result


def retrieve(service: Any, selection: Mapping[str, Any], *, cut: int,
             position: Mapping[str, Any] | None,
             index_binding: Mapping[str, Any] | None = None, wait=None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return a qualified page and a private position for Core's signed cursor."""
    reader = reader_steps(service, selection, cut=cut, position=position, index_binding=index_binding,
                          source_wait=wait if selection["mode"] == "source_read" else None)
    external = selection.get("collection")
    answer = None
    while True:
        try:
            payload = reader.send(answer)
        except StopIteration as done:
            return done.value
        release = wait is not None and payload["operation"] in ("search", "status")
        with wait(cut, project=external not in _EXTERNAL_COLLECTIONS) if release else nullcontext():
            answer = (_request(payload, external_collection=external, source_read=False) if external in _EXTERNAL_COLLECTIONS
                      else _request(payload))
        wait = None  # Any refill is part of the same authenticated delivery snapshot.


def reader_steps(service: Any, selection: Mapping[str, Any], *, cut: int,
                 position: Mapping[str, Any] | None, index_binding: Mapping[str, Any] | None = None,
                 preview_candidates: int | None = None, source_wait=None
                 ) -> Generator[dict[str, Any], dict[str, Any] | None, tuple[dict[str, Any], dict[str, Any] | None]]:
    """Yield only the transport work. All authorization stays on the held Store thread.

    The single reader and the concurrent collection reader resume these same
    checks for every page, including a refill after a custody rejection.
    """
    mode = selection["mode"]
    # This cache lives only within this authenticated held read operation. It
    # avoids reloading one canonical file for every occurrence, not custody checks.
    canonical_cache: dict[str, Any] = {}
    result: dict[str, Any] = {
        "mode": mode, "purpose": selection["purpose"], "project_commit_cut": cut,
        "state": "none", "snapshot": None, "recipe_id": None,
        "coverage": {}, "candidate_scope": {}, "items": [], "next_cursor": None,
    }
    selection = normalize(selection)
    external_collection = selection.get("collection")
    binding = {}
    expected = None
    if not external_collection:
        physical = service._store.read_observation_cut()
        binding = {"mission_id": service._mission_id, "project_id": service.project_id,
                   "root_identity": index_scope(service, physical)["root_identity"], "project_commit_cut": cut}
        lineage = enrolled_lineage(service, physical["root_identity"])
        if lineage is not None:
            expected = lineage["index"]

    def request_reader(payload, *, source_read=False):
        if expected is not None:
            if payload.get("index_id", expected) != expected:
                _error("research_read_cursor_invalid", "Discovery selection differs from the transferred index.")
            payload = {**payload, "index_id": expected}
        if source_read:
            # Only the synchronous exact reader can release its own scope here.
            # Keep just the raw wire data across the wait. A page image has a
            # separate preflight and must earn fresh source authority on return.
            edition_status = None
            if source_wait is not None:
                canonical_cache.clear()
            with source_wait(cut, project=not external_collection) if source_wait is not None else nullcontext():
                answer = _request(payload, source_read=True, external_collection=external_collection)
                if (source_wait is not None and external_collection == "mission-archive"
                        and payload["operation"] == "read" and answer.get("status") == "ok"
                        and answer.get("source", {}).get("corpus") == "external"):
                    edition_status = _edition_status(answer)
            if external_collection:
                return _external_reply(answer, payload["operation"], external_collection, canonical_cache,
                                       edition_status=edition_status)
        else:
            if external_collection:
                payload = {**payload, "corpora": ["external"]}
            answer = yield payload
            if external_collection:
                return _external_reply(answer, payload["operation"], external_collection, canonical_cache)
        if expected is not None and answer.get("status") == "ok" and answer.get("index_id") != expected:
            raise WorkspaceIntegrityError("discovery reader answered from a different transferred index")
        return answer

    if mode == "discovery_status":
        observed = yield from request_reader({"operation": "status", **binding})
        result.update(state="present", snapshot=observed.get("snapshot"), recipe_id=observed.get("recipe_id"),
                      coverage={"index_id": observed.get("index_id"), "configured": True,
                                "declared_inputs": observed.get("coverage", []),
                                "project_commit_cut": cut,
                                "meaning": "Derived reader availability does not certify complete indexing or mathematical coverage."})
        return result, None
    if mode == "source_read":
        if external_collection == "mission-archive" and selection.get("representation") == "page_image":
            _error("research_discovery_request_invalid", "Scientific editions contain text and file locators. Request text or original_info.")
        request = {"operation": "read", "handle": selection["handle"],
                   "before": selection.get("before", 0), "after": selection.get("after", 0)}
        observed = yield from request_reader(request, source_read=True)
        # Before Core has authorized a source, the result cannot disclose
        # whether that handle exists in another Mission or physical Store.
        if (observed.get("status") == "unavailable"
            or not _source_authorized(service, observed["source"], cut, canonical_cache=canonical_cache)):
            result.update(state="unavailable", coverage={"reason": "source_not_available_to_this_reader"})
            return result, None
        result.update(state="present", snapshot=observed.get("snapshot"),
                      coverage={"index_id": observed.get("index_id"), "scope": "exact_source_selection"})
        representation = selection.get("representation", "text")
        if representation == "original_info":
            observed = {k: v for k, v in observed.items() if k not in {"passage", "passages"}}
            if observed["source"].get("corpus") == "internal" and observed["source"].get("metadata", {}).get("canonical_record"):
                from .discovery_semantic import canonical_source_document
                from .json_support import canonical_json_bytes
                document = canonical_source_document(service, observed["source"], cut=cut, cache=canonical_cache)
                observed["authenticated_record"] = {"media_type": "application/json",
                    "sha256": observed["source"]["original"]["sha256"],
                    "scope": "complete_schema_owned_canonical_record_referenced_artifacts_not_expanded",
                    "readable_content": canonical_json_bytes(document).decode("utf-8")}
        elif representation == "page_image":
            if type(selection.get("page_number")) is not int or selection["page_number"] < 1:
                _error("research_discovery_request_invalid", "A page-image read requires an exact positive page number.")
            image_result = yield from request_reader({"operation": "render_page", "handle": selection["handle"],
                                     "page_number": selection["page_number"],
                                     "index_id": observed["index_id"]}, source_read=True)
            if source_wait is not None and not _source_authorized(
                    service, observed["source"], cut, canonical_cache=canonical_cache):
                result.update(state="unavailable", snapshot=None, coverage={"reason": "source_not_available_to_this_reader"})
                return result, None
            if image_result.get("status") == "unavailable":
                result.update(state="unavailable", coverage={**result["coverage"], "reason": image_result["reason"]})
                return result, None
            if image_result.get("source", observed["source"]) != observed["source"]:
                raise WorkspaceIntegrityError("rendered page substituted the selected source")
            result["page_images"] = image_result["page_images"]
            observed = {k: v for k, v in observed.items() if k not in {"passage", "passages"}}
            observed["page_number"] = selection["page_number"]
        _qualify_source(service, observed, cut=cut, purpose=selection["purpose"], cache=canonical_cache,
                        external_collection=external_collection)
        _compact_source_context(observed)
        result["items"] = [observed]
        return result, None
    query = selection
    if mode != "discover":
        _error("research_discovery_request_invalid", "Discovery batches are orchestrated by the shared research reader.")
    position_fields = {"index_id", "snapshot", "offset", "recipe_id"}
    if position is None and query.get("ranking_depth") == "preview":
        preview_candidates = PREVIEW_CANDIDATES
    if position is not None:
        ranked = position_fields | {"ranking_profile"}
        if not isinstance(position, Mapping) or set(position) not in (
                position_fields, ranked, ranked | {"preview_candidates"}):
            _error("research_read_cursor_invalid", "Mathematical discovery continuation has an invalid index binding.")
        # Never substitute a current default for an authenticated width.
        preview_candidates = position.get("preview_candidates")
        if (("preview_candidates" in position and preview_candidates is None)
                or (query.get("ranking_depth") == "preview" and preview_candidates is None)
                or (query.get("ranking_depth") == "full" and preview_candidates is not None)):
            _error("research_read_cursor_invalid", "Invalid Discovery preview binding.")
    if preview_candidates is not None and (
            type(preview_candidates) is not int or preview_candidates < 1
            or (query["matching"] != "description" and not (
                query["matching"] == "combined" and query.get("ranking_depth") == "preview"))
            or position is not None and not position.get("ranking_profile")):
        _error("research_read_cursor_invalid", "Invalid Discovery preview binding.")
    offset = 0 if position is None else position["offset"]
    snapshot = None if position is None else position["snapshot"]
    index_id = None if position is None else position["index_id"]
    recipe_id = None if position is None else position["recipe_id"]
    semantic = query["matching"] in {"description", "combined"}
    ranking_profile = None if position is None else position.get("ranking_profile")
    pinned_method = position is not None
    if position is not None:
        if semantic and ranking_profile is None:
            # The old cursor predates selectable reranking. Continue its actual
            # cosine procedure explicitly, never the newly configured default.
            ranking_profile = LEGACY_RANKING_PROFILE
        if ((semantic and (not isinstance(ranking_profile, str) or not ranking_profile))
            or (not semantic and ranking_profile is not None)):
            _error("research_read_cursor_invalid", "Discovery continuation has an invalid ranking profile.")
    if index_binding is not None:
        if (set(index_binding) != {"index_id", "snapshot"}
            or not isinstance(index_binding["index_id"], str)
            or type(index_binding["snapshot"]) is not int):
            raise WorkspaceIntegrityError("invalid private discovery batch binding")
        if position is not None and (index_id, snapshot) != (index_binding["index_id"], index_binding["snapshot"]):
            _error("research_read_cursor_invalid", "Discovery continuation differs from the selected batch snapshot.")
        index_id, snapshot = index_binding["index_id"], index_binding["snapshot"]
    items: list[dict[str, Any]] = []
    observed: dict[str, Any] = {}
    while len(items) < query["page_size"]:
        request = {"operation": "search", **binding, "query": query["query"],
                   "matching": query["matching"], "corpora": query["corpora"],
                   "revision_scope": query["revision_scope"], "limit": query["page_size"] - len(items),
                   "offset": offset}
        if "source_ids" in query:
            request["source_ids"] = query["source_ids"]
        for name in ("text_mode", "exclude", "bibliography"):
            if name in query:
                request[name] = query[name]
        for name, value in (("snapshot", snapshot), ("index_id", index_id), ("recipe_id", recipe_id)):
            if value is not None:
                request[name] = value
        if semantic and ranking_profile is not None:
            request["ranking_profile"] = ranking_profile
        if preview_candidates is not None:
            request["candidate_limit"] = preview_candidates
        observed = yield from request_reader(request)
        if preview_candidates is not None:
            width = observed.get("candidate_scope", {}).get("candidate_limit_per_channel")
            if type(width) is not int or width != preview_candidates:
                raise WorkspaceIntegrityError("Discovery reader changed the semantic preview width")
        observed_profile = observed.get("ranking_profile")
        if semantic and observed_profile is None:
            # Reader releases before the ranking extension implement only the
            # legacy procedure. A pinned newer profile still fails comparison.
            observed_profile = LEGACY_RANKING_PROFILE
        if ((semantic and (not isinstance(observed_profile, str) or not observed_profile))
            or (not semantic and observed_profile is not None)):
            raise WorkspaceIntegrityError("discovery reader returned an invalid ranking profile")
        current_binding = (observed.get("index_id"), observed.get("snapshot"),
                           observed.get("recipe_id"), observed_profile)
        if ((index_id is not None and current_binding[:2] != (index_id, snapshot))
            or (pinned_method and current_binding[2:] != (recipe_id, ranking_profile))):
            _error("research_read_cursor_invalid", "The discovery index, matching recipe or ranking profile changed during continuation.")
        index_id, snapshot, recipe_id, ranking_profile = current_binding
        pinned_method = True
        if not isinstance(index_id, str) or type(snapshot) is not int:
            raise WorkspaceIntegrityError("discovery reader omitted its exact index snapshot")
        for item in observed["items"]:
            if any(member.get("source", {}).get("corpus") not in query["corpora"]
                   for member in (item, *item.get("work_matches", []), *item.get("occurrences", []))):
                raise WorkspaceIntegrityError("discovery reader returned data outside the requested corpus")
            authorized = _authorized_hit(service, item, cut=cut, current=query["revision_scope"] == "current",
                purpose=query["purpose"], canonical_cache=canonical_cache, external_collection=external_collection)
            if authorized is not None:
                items.append(authorized)
        next_offset = observed.get("next_offset")
        if next_offset is None:
            break
        if type(next_offset) is not int or next_offset <= offset:
            raise WorkspaceIntegrityError("discovery continuation did not advance")
        offset = next_offset
    candidate_scope = dict(observed.get("candidate_scope", {}))
    if preview_candidates is not None:
        candidate_scope["preview_candidates"] = preview_candidates
    if external_collection == "mission-archive":
        candidate_scope["edition_scope"] = (
            "Retained published revisions, including superseded and corrected work. "
            "Current extraction does not mean current scientific standing. Check linked revisions and qualifications.")
    if semantic:
        if ("ranking_profile" in candidate_scope
            and candidate_scope["ranking_profile"] != ranking_profile):
            raise WorkspaceIntegrityError("discovery ranking attribution differs from its continuation binding")
        candidate_scope["ranking_profile"] = ranking_profile
    result.update(state="present" if items else "none", snapshot=snapshot, recipe_id=recipe_id,
                  items=items, coverage={**_compact_coverage(observed.get("coverage", {})), "index_id": index_id,
                    "current_source_authority": "rechecked_by_core", "project_commit_cut": cut},
                  candidate_scope=candidate_scope)
    continuation = None if next_offset is None else {
        "index_id": index_id, "snapshot": snapshot, "offset": next_offset, "recipe_id": recipe_id,
        **({"ranking_profile": ranking_profile} if semantic else {}),
        **({"preview_candidates": preview_candidates} if preview_candidates is not None else {}),
    }
    return page_delivery(result, later=int(continuation is not None)), continuation
