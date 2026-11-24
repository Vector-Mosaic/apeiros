"""Construct and authenticate the empty native temporal index of a new Mission."""

from __future__ import annotations

import hashlib
import sqlite3
from . import native_store as native
from . import native_store_profile as profile
from .json_support import canonical_json_bytes, loads_strict_json_object

_FIELDS = frozenset({"contract_version", "profile", "format_id", "native_sha256", "project_id",
    "source_project_commit", "target_schema_contract", "initial_index_descriptor",
    "canonical_authority_digest", "owner_command_id", "owner_principal", "actor", "created_at"})


def initialize(connection, *, project_id, canonical_authority_digest, owner_command_id, actor, created_at):
    """Called inside the empty scientific schema transaction before commit zero exists."""
    from . import workspace_store as store
    bridge = native.bridge_for(connection)
    if (not connection.in_transaction or bridge.format_id not in (native.PREDECESSOR_FORMAT_ID, native.POSTING_SEGMENT_FORMAT_ID)
            or bridge.reader_admission is not None or bridge.writer_admission is not None
            or profile.has_profile(connection)
            or connection.execute("SELECT 1 FROM workspace_metadata LIMIT 1").fetchone()
            or connection.execute("SELECT 1 FROM project_commit LIMIT 1").fetchone()):
        profile._fail("native genesis requires a fresh empty schema and its current writable released engine")
    # The original scientific migrations include the historical Python index table.
    # At genesis it has never contained or served an index.
    if connection.execute("SELECT 1 FROM owner_content_index_node LIMIT 1").fetchone():
        profile._fail("native genesis found an existing owner-content index")
    connection.execute("DROP TABLE owner_content_index_node")
    request = canonical_json_bytes({"action": "initialize_empty_project", "project_id": project_id})
    try:
        result = connection.execute("SELECT rhx_import(?)", (request.decode(),)).fetchone()[0]
    except sqlite3.Error as exc:
        raise store.WorkspaceIntegrityError(f"release native index could not initialize the empty project: {exc}") from exc
    descriptor = native.validate_descriptor(loads_strict_json_object(result), bridge.profile_digest)
    bridge.call("rhx_finalize", None, descriptor)
    for statement in (*profile.declared_schema()["store"], profile.WITNESS_DDL):
        connection.execute(statement)
    contract = profile.contract_value(profile.physical_contract(connection))
    from .workspace_paths import attest_current_principal, stable_principal_owner_binding
    owner_principal = stable_principal_owner_binding(attest_current_principal()) if owner_command_id is not None else None
    value = dict(contract_version=4, profile=profile.TAG, format_id=bridge.format_id,
        native_sha256=bridge.library_sha256, project_id=project_id, source_project_commit=-1,
        target_schema_contract=contract, initial_index_descriptor=descriptor,
        canonical_authority_digest=canonical_authority_digest, owner_command_id=owner_command_id,
        owner_principal=owner_principal, actor=actor, created_at=created_at)
    payload = store.canonical_payload(value)
    connection.execute("INSERT INTO rhx_store_profile VALUES(1,?,?)", (payload.text, payload.sha256))
    return payload.sha256


def read_origin(connection, *, schema_contract=None):
    """Qualified C0 binding; earlier introductions have an ordinary physical genesis."""
    # The cut's already-selected ordinary schema cannot carry a native genesis
    # commitment. Avoid parsing old introduction manifests on this hot path,
    # including while an old source is being authenticated during adoption.
    if schema_contract is not None and schema_contract != profile.declared_physical_contract(13):
        return None
    if not profile.has_profile(connection):
        return None
    if connection.execute("SELECT 1 FROM rhx_store_profile WHERE singleton=1 AND "
            "json_extract(witness_json,'$.contract_version')=4").fetchone() is None:
        return None
    return profile._authenticated_witness(connection)


def verify_witness(connection, value, row, payload, bridge):
    from . import workspace_store as store
    if (value.keys() != _FIELDS or payload.text != row["witness_json"] or payload.sha256 != row["witness_sha256"]
            or value["profile"] != profile.TAG or value["format_id"] not in (native.PREDECESSOR_FORMAT_ID, native.POSTING_SEGMENT_FORMAT_ID)
            or type(value["source_project_commit"]) is not int or value["source_project_commit"] != -1
            or any(not profile._is_digest(value[k]) for k in ("native_sha256", "canonical_authority_digest"))
            or not all(type(value[k]) is str and value[k] for k in ("project_id", "actor", "created_at"))
            or (value["owner_command_id"] is not None and
                (type(value["owner_command_id"]) is not str or not value["owner_command_id"]))
            or (value["owner_command_id"] is None) != (value["owner_principal"] is None)
            or (value["owner_principal"] is not None and
                (type(value["owner_principal"]) is not str or not value["owner_principal"]))
            or value["target_schema_contract"] != profile.declared_physical_contract(13)):
        profile._fail("native genesis witness bytes, authority or schema differ")
    descriptor = native.validate_descriptor(value["initial_index_descriptor"], bridge.profile_digest_for_format(value["format_id"]))
    if descriptor["generation"] != 1:
        profile._fail("native genesis descriptor is not the construction generation")
    native.validate_reader_for_producer(bridge, value["native_sha256"], genesis_format_id=value["format_id"])
    root = store._root6_commitment(project_id=value["project_id"], schema_contract=value["target_schema_contract"],
        project_commit_no=0, canonical_authority_digest=value["canonical_authority_digest"],
        predecessor_project_commit_no=None, predecessor_root_digest=None, predecessor_transition_head_digest=None,
        transition_head_digest=None, native_genesis_digest=payload.sha256)
    origin = connection.execute("SELECT * FROM project_commit WHERE commit_no=0").fetchone()
    metadata = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
    if (origin is None or metadata is None or metadata["project_id"] != value["project_id"]
            or metadata["root_digest_version"] != 6 or metadata["operating_mode"] != "mission_runtime"
            or origin["project_id"] != value["project_id"] or origin["root_digest"] != root
            or origin["canonical_authority_digest"] != value["canonical_authority_digest"]
            or origin["command_id"] is not None or origin["transition_head_digest"] is not None
            or origin["created_at"] != value["created_at"] or origin["created_by"] != value["actor"]):
        profile._fail("native genesis differs from the original scientific root")
    if metadata["current_project_commit"] == 0:
        manifest = connection.execute("SELECT length(manifest),substr(manifest,1,65537) FROM rhx_index_meta WHERE singleton=1").fetchone()
        if (metadata["current_root_digest"] != root or metadata["transition_head_digest"] is not None
                or metadata["canonical_authority_digest"] != value["canonical_authority_digest"]
                or manifest is None or not 0 < manifest[0] <= 65536
                or hashlib.sha256(manifest[1]).hexdigest() != descriptor["root_digest"]):
            profile._fail("current native genesis differs from its authenticated empty descriptor")
    return value
