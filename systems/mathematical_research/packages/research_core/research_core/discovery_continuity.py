"""Keep a Discovery index's original namespace across authenticated stopped transfers.

An enrollment is installed only by the operator after Core inspects the actual
successor writer. Ordinary Stores have no enrollment. The source authority
of each indexed object remains the physical Store that accepted its commit.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Mapping

from .json_support import canonical_json_bytes
from .workspace_store import WorkspaceIntegrityError

DIRECTORY = Path("/etc/apeiros/discovery-continuity")
SCHEMA = "mathematical_research.discovery_stopped_transfer.v1"
CUT_FIELDS = ("project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest")
HEX = re.compile(r"[a-f0-9]{64}\Z")


def enrollment_path(project: str, mission: str, root: str) -> Path:
    name = hashlib.sha256(canonical_json_bytes([project, mission, root])).hexdigest()
    return DIRECTORY / (name + ".json")


def read_enrollment(path: Path) -> dict | None:
    if os.name != "posix":
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        entry = os.fstat(fd)
        if (path.parent.resolve(strict=True) != path.parent
                or path.parent.stat().st_uid != 0 or path.parent.stat().st_mode & 0o022
                or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
                or entry.st_uid != 0 or entry.st_mode & 0o022 or entry.st_size > 65536):
            raise WorkspaceIntegrityError("Discovery transfer enrollment is not in protected operator custody")
        doc = json.loads(stream.read(65537))
    return doc


def validate_chain(document: dict, project: str, mission: str, physical_root: str) -> None:
    if (not isinstance(document, dict) or set(document) !=
            {"schema", "project", "mission", "index", "origin", "transfers"}
            or document["schema"] != SCHEMA or document["project"] != project
            or document["mission"] != mission or not HEX.fullmatch(document["index"])
            or not HEX.fullmatch(document["origin"]) or not document["transfers"]):
        raise WorkspaceIntegrityError("Discovery transfer enrollment differs from the selected Mission")
    prior = document["origin"]
    last_cut = -1
    last_epoch = 0
    for edge in document["transfers"]:
        if (not isinstance(edge, dict) or set(edge) != {"source", "target", "grant_sha256", "accepted_cut", "writer_epoch"}
                or edge["source"] != prior or edge["target"] == prior or not HEX.fullmatch(edge["target"])
                or not HEX.fullmatch(edge["grant_sha256"]) or type(edge["writer_epoch"]) is not int
                or edge["writer_epoch"] <= last_epoch):
            raise WorkspaceIntegrityError("Discovery transfer enrollment does not form an ordered lineage")
        cut = edge["accepted_cut"]
        if (set(cut) != set(CUT_FIELDS) or type(cut["project_commit"]) is not int
                or cut["project_commit"] < max(0, last_cut) or not HEX.fullmatch(cut["root_digest"])
                or not HEX.fullmatch(cut["canonical_authority_digest"])
                or (cut["transition_head_digest"] is not None and not HEX.fullmatch(cut["transition_head_digest"]))):
            raise WorkspaceIntegrityError("Discovery transfer enrollment has an invalid accepted cut")
        prior, last_cut, last_epoch = edge["target"], cut["project_commit"], edge["writer_epoch"]
    if prior != physical_root:
        raise WorkspaceIntegrityError("Discovery transfer enrollment is for another physical Store")


def enrolled_lineage(service: Any, physical_root: str, *, refresh: bool = False) -> dict | None:
    key = (service.project_id, service._mission_id, physical_root)
    cached = getattr(service, "_discovery_transfer_enrollment", None)
    if not refresh and isinstance(cached, tuple) and cached[0] == key:
        return cached[1]
    document = read_enrollment(enrollment_path(*key))
    if document is not None:
        validate_chain(document, *key)
        for edge in document["transfers"]:
            cut = edge["accepted_cut"]
            writer = service._store.read_stopped_transfer_writer(edge["writer_epoch"])
            if (writer.get("stopped_transfer_sha256") != edge["grant_sha256"]
                    or writer.get("source_root_identity") != edge["source"] or writer.get("target_root_identity") != edge["target"]
                    or writer.get("canonical_freshness_sha256") != cut["canonical_authority_digest"]):
                raise WorkspaceIntegrityError("Discovery enrollment differs from its committed stopped transfer writer")
            actual = service._store.read_observation_cut(cut_project_commit=cut["project_commit"])
            if actual["root_identity"] != physical_root or any(actual[k] != cut[k] for k in CUT_FIELDS):
                raise WorkspaceIntegrityError("Discovery transfer cut differs from the selected physical Store")
    service._discovery_transfer_enrollment = (key, document)
    return document


def origin_at(lineage: dict, project_commit: int) -> str:
    origin = lineage["origin"]
    for edge in lineage["transfers"]:
        if project_commit <= edge["accepted_cut"]["project_commit"]:
            break
        origin = edge["target"]
    return origin


def index_scope(service: Any, observed: Mapping[str, Any]) -> dict:
    """The index namespace stays fixed; the physical origin changes after the accepted cut."""
    physical = observed["root_identity"]
    lineage = enrolled_lineage(service, physical)
    if lineage is None:
        return {"root_identity": physical}
    origin = origin_at(lineage, observed["project_commit"])
    scope = {"root_identity": lineage["origin"]}
    if origin != lineage["origin"]:
        scope["source_physical_root_identity"] = origin
    return scope


def scientific_binding(index_binding: Mapping[str, Any]) -> dict:
    result = dict(index_binding)
    if "source_physical_root_identity" in result:
        result["root_identity"] = result.pop("source_physical_root_identity")
    return result
