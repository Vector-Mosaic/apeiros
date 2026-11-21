"""Introduce a verified temporal native index on its original schema13 Store.

The caller holds the stopped Store's normal exclusion and SQLite transaction.
Scientific rows and all prior root commitments remain in their original form.
This owner neither rebuilds the index nor takes over a research principal.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256

from . import native_store as native
from . import native_store_profile as profile
from . import workspace_schema as schema
from . import workspace_store as store
from .json_support import loads_strict_json_object
from .owner_content_access import OwnerContentDelta
from .workspace_paths import WorkspacePaths, attest_current_principal, stable_principal_owner_binding

_FIELDS = (profile._WITNESS_FIELDS - {"extraction_closure_sha256"}) | {"root_identity", "source_database_identity", "source_writer_digest", "construction"}
_ISSUER = object()


def _require(condition, message):
    if not condition:
        raise store.WorkspaceIntegrityError(f"schema13 native introduction: {message}")


def _born_on_python13(connection):
    _require(connection.execute(
        "SELECT 1 FROM workspace_root_contract_transition LIMIT 1"
    ).fetchone() is None, "source has an earlier registered Store transition")


def _source_facts(connection, project_id, cut, physical):
    """Authenticate the actual Python descriptor and scientific root at B or P."""
    registered = schema.registered_schema_contract(13)
    original = replace(physical, schema_version=13, migration_digest=registered["migration_set_digest"],
                       schema_object_digest=registered["schema_object_digest"])
    contents = store._root6_transition_bindings_at_cut(
        connection, project_id=project_id, project_commit_no=cut, schema_contract=registered,
        _profile_anchor_schema=original, _authenticate_python13_genesis=True,
    )
    row = connection.execute("SELECT * FROM project_commit WHERE commit_no=?", (cut,)).fetchone()
    _require(contents.owner_content_index is not None and not native.is_native_descriptor(contents.owner_content_index),
             "source cut does not authenticate a Python descriptor")
    tail = profile._validate_source_tail(dict(
        project_id=project_id, project_commit=cut, root_digest=row["root_digest"],
        transition_head_digest=row["transition_head_digest"], canonical_authority_digest=row["canonical_authority_digest"],
        schema_version=13, root_digest_version=6, current_dependency_root_digest=contents.current_dependency_root_digest,
        current_dependency_entry_count=contents.current_dependency_entry_count,
        capture_coverage_root_digest=contents.capture_coverage.root_digest,
        capture_coverage_entry_count=contents.capture_coverage.entry_count,
    ))
    return tail, dict(contents.owner_content_index)


@dataclass(frozen=True, slots=True)
class SourceAnchor:
    """A held physical preimage. Accessors return unshared scientific values."""
    connection: object
    paths: WorkspacePaths
    _metadata: str
    _tail: str
    _descriptor: str
    database_identity: tuple[int, int]
    writer_epoch: int
    owner: str
    writer_digest: str
    _issuer: object

    @property
    def metadata(self):
        return loads_strict_json_object(self._metadata)

    @property
    def tail(self):
        return loads_strict_json_object(self._tail)

    @property
    def descriptor(self):
        return loads_strict_json_object(self._descriptor)


def _current_metadata(connection):
    item = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
    _require(item is not None, "missing Store metadata")
    return dict(item)


def _quiesced_writer(connection, metadata):
    row = store._validated_writer_epoch_tail(connection, project_id=metadata["project_id"])
    _require(metadata["lifecycle"] == "quiesced" and metadata["current_writer_epoch"] is None
             and row is not None and row["lifecycle"] == "quiesced" and connection.execute(
                 "SELECT 1 FROM writer_epoch WHERE lifecycle='active' LIMIT 1").fetchone() is None,
             "requires the actual cleanly quiesced writer")
    _require(row["owner"] == stable_principal_owner_binding(attest_current_principal()),
             "publisher must run as the preceding service principal")
    return row


def anchor_source(connection, paths):
    """Bind the real schema, cut, owner and physical database before any DDL."""
    _require(isinstance(paths, WorkspacePaths) and connection.in_transaction
             and not schema._is_read_only_workspace_snapshot(connection)
             and not profile.has_profile(connection), "requires the original stopped writable Store transaction")
    metadata = _current_metadata(connection)
    _require(profile._publication_root_identity(connection, metadata, paths) == metadata["root_identity"],
             "connected database has a different physical root")
    _require((metadata["schema_version"], metadata["root_digest_version"], metadata["operating_mode"])
             == (13, 6, "mission_runtime") and metadata["current_project_commit"] > 0
             and schema.owner_content_current_root_storage(metadata["application_version"]),
             "requires a schema13-born research Store")
    physical = schema.verify_schema_contract(connection)
    _require(profile.contract_value(physical) == schema.registered_schema_contract(13),
             "unrecognized original scientific schema")
    _born_on_python13(connection)
    store._reject_nonterminal_canonical_transaction(connection, operation="schema13 native introduction")
    writer = _quiesced_writer(connection, metadata)
    tail, descriptor = _source_facts(connection, metadata["project_id"], metadata["current_project_commit"], physical)
    _require((tail["root_digest"], tail["transition_head_digest"], tail["canonical_authority_digest"]) ==
             (metadata["current_root_digest"], metadata["transition_head_digest"], metadata["canonical_authority_digest"]),
             "metadata disagrees with authenticated scientific source")
    database = paths.database.stat()
    return SourceAnchor(connection, paths, store.canonical_payload(metadata).text,
                        store.canonical_payload(tail).text, store.canonical_payload(descriptor).text,
                        (database.st_dev, database.st_ino),
                        writer["epoch"], writer["owner"], writer["row_digest"], _ISSUER)


def _original_writer(connection, value):
    epoch = value["writer_epoch"]
    _require(type(epoch) is int and epoch >= 2 and profile._is_digest(value["source_writer_digest"]),
             "invalid original writer binding")
    original = store._validated_exact_writer(connection, project_id=value["project_id"], epoch=epoch - 1,
                                             error="schema13 native introduction lost its predecessor writer")
    _require(original["lifecycle"] == "quiesced" and original["owner"] == value["actor"]
             and original["row_digest"] == value["source_writer_digest"], "predecessor writer changed")


def _verify_journal_job(connection, value, construction):
    from . import schema13_index_snapshot as snapshot
    from .schema13_journal_origin import read_origin
    row = connection.execute(
        "SELECT substr(CAST(request_json AS BLOB),1,?) FROM rhx_rebuild_job WHERE singleton=1",
        (snapshot.MAX_REQUEST_BYTES + 1,),
    ).fetchone()
    _require(row is not None and isinstance(row[0], bytes) and 0 < len(row[0]) <= snapshot.MAX_REQUEST_BYTES,
             "retained native journal request is absent or malformed")
    request = snapshot.validate_request(loads_strict_json_object(row[0]))
    _require(snapshot.request_digest(request) == value["request_sha256"]
             and request["software"]["native_sha256"] == value["native_sha256"]
             and request["software"]["format_id"] == value["format_id"],
             "retained native journal producer or request differs")
    origin = read_origin(connection, request)
    _require(all(construction[k] == item for k, item in origin.items()),
             "retained native journal origin differs from the replay certificate")


def _verify_construction(connection, value, physical, bridge):
    from .schema13_index_transition import validate_publication_binding
    construction = validate_publication_binding(value["construction"])
    origin = profile._validate_source_tail(construction["zero_tail"])
    captured = profile._validate_source_tail(construction["captured_source_tail"])
    end = profile._validate_source_tail(value["source_tail"])
    project = value["project_id"]
    _require(origin["project_commit"] == 0 and 0 < captured["project_commit"] <= end["project_commit"]
             and all(t["project_id"] == project and t["schema_version"] == 13 for t in (origin, captured, end))
             and construction["original_root_identity"] == value["root_identity"]
             and (construction["source_cut"], construction["source_root_digest"], construction["source_journal_digest"],
                  construction["source_authority_digest"]) ==
                 (end["project_commit"], end["root_digest"], end["transition_head_digest"], end["canonical_authority_digest"])
             and construction["request_sha256"] == value["request_sha256"]
             and construction["catchup_count"] == end["project_commit"],
             "journal replay differs from its enrolled original, zero or final cut")
    semantic_profile = bridge.profile_digest_for_format(value["format_id"])
    native.validate_descriptor(construction["seed_descriptor"], semantic_profile)
    native.validate_descriptor(construction["descriptor"], semantic_profile)
    # A historical root seals the descriptor in its original scientific
    # journal. Its physical Python pages may have been retired long ago.
    store._validated_commit_envelope(connection, project_id=project, commit_no=0,
                                     _validate_root6_generation=False)
    zero_facts = _source_facts(connection, project, 0, physical)
    captured_facts = _source_facts(connection, project, captured["project_commit"], physical)
    end_facts = (captured_facts if captured["project_commit"] == end["project_commit"] else
                 _source_facts(connection, project, end["project_commit"], physical))
    _require(zero_facts == (origin, construction["initial_source_descriptor"]) and captured_facts[0] == captured
             and end_facts == (end, construction["source_descriptor"]),
             "replayed history differs from original zero, captured or final scientific commitments")
    _verify_journal_job(connection, value, construction)
    return construction["descriptor"]


def verify_witness(connection, value, row, payload, bridge):
    database_identity = value.get("source_database_identity")
    _require(set(value) == _FIELDS and type(value["contract_version"]) is int and value["contract_version"] == 3
             and value["profile"] == profile.TAG and value["format_id"] == native.FORMAT_ID
             and type(value["source_project_commit"]) is int and value["source_project_commit"] > 0
             and payload.text == row["witness_json"] and payload.sha256 == row["witness_sha256"]
             and profile._is_digest(value["root_identity"])
             and type(database_identity) is list and len(database_identity) == 2
             and all(type(item) is int and item >= 0 for item in database_identity)
             and value["source_schema_contract"] == schema.registered_schema_contract(13)
             and value["target_schema_contract"] == profile.declared_physical_contract(13),
             "witness shape, canonical seal, original schema or native schema differs")
    _born_on_python13(connection)
    physical = profile.physical_contract(connection, allow_sealed_delete=schema.connection_profile(connection).journal_mode == "delete")
    previous = _verify_construction(connection, value, physical, bridge)
    initial = native.validate_descriptor(value["initial_index_descriptor"], bridge.profile_digest_for_format(value["format_id"]))
    _require(initial["generation"] == previous["generation"] + 1, "first native descriptor is not the immediate successor")
    _original_writer(connection, value)
    native.validate_reader_for_producer(bridge, value["native_sha256"])
    tail = profile._verify_source_root_link(connection, value)
    return profile._witness_boundary(connection, value, payload, tail)


def publish(connection, *, source, verified_index, command_id, created_at):
    """Append P+1 in the caller's original transaction after its physical install."""
    from .schema13_index_transition import VerifiedIndex
    from .retained_migration_seed import _manifest
    _require(type(source) is SourceAnchor and source._issuer is _ISSUER and source.connection is connection
             and connection.in_transaction and not profile.has_profile(connection),
             "publication has no original stopped source anchor")
    _require(type(verified_index) is VerifiedIndex, "publication requires a verified native construction")
    metadata = _current_metadata(connection)
    database = source.paths.database.stat()
    _require(metadata == source.metadata and
             (database.st_dev, database.st_ino) == source.database_identity and
             profile._publication_root_identity(connection, metadata, source.paths) == source.paths.root_identity,
             "physical Store or source metadata changed")
    writer = _quiesced_writer(connection, metadata)
    _require((writer["epoch"], writer["row_digest"], writer["owner"]) ==
             (source.writer_epoch, source.writer_digest, source.owner), "original writer was replaced")
    for key, text in (("command_id", command_id), ("created_at", created_at)):
        store._require_text(text, key)
    bridge = native.bridge_for(connection)
    _require(bridge.format_id == native.FORMAT_ID and bridge.reader_admission is None and bridge.writer_admission is None,
             "original Store requires a writable native runtime independent of staging derivative grants")
    native.validate_reader_for_producer(bridge, bridge.library_sha256)
    construction = verified_index.publication_binding()
    value = dict(contract_version=3, profile=profile.TAG, format_id=bridge.format_id, native_sha256=bridge.library_sha256,
                 project_id=metadata["project_id"], source_project_commit=metadata["current_project_commit"],
                 source_root_digest=metadata["current_root_digest"], source_transition_head_digest=metadata["transition_head_digest"],
                 source_schema_contract=schema.registered_schema_contract(13), target_schema_contract=profile.declared_physical_contract(13),
                 root_identity=source.paths.root_identity, source_database_identity=list(source.database_identity),
                 command_id=command_id, actor=source.owner, writer_epoch=source.writer_epoch + 1,
                 created_at=created_at, canonical_authority_digest=metadata["canonical_authority_digest"], source_writer_digest=source.writer_digest,
                 request_sha256=construction["request_sha256"],
                 source_tail=source.tail, construction=construction)
    connection.execute(profile.WITNESS_DDL)
    physical = profile.physical_contract(connection)
    _require(profile.contract_value(physical) == value["target_schema_contract"], "target physical schema differs")
    previous = _verify_construction(connection, value, physical, bridge)
    _require(construction["source_descriptor"] == source.descriptor, "Python descriptor differs from the stopped source")
    manifest, _next_page = _manifest(connection)
    cut = value["source_project_commit"]
    _require(sha256(manifest).hexdigest() == previous["root_digest"] and
             native.NativeIndex(bridge, previous).temporal_info() ==
             {"enabled": True, "project_id": value["project_id"], "latest_cut": cut},
             "installed native manifest differs from the verified scientific endpoint")
    successor = native._apply_delta_stream(bridge.save_content, previous, OwnerContentDelta(), store_cut={
        "project_id": value["project_id"], "previous": cut, "target": cut + 1,
    })
    value["initial_index_descriptor"] = native.validate_descriptor(successor, bridge.profile_digest)
    payload = store.canonical_payload(value)
    connection.execute("INSERT INTO rhx_store_profile VALUES(1,?,?)", (payload.text, payload.sha256))
    next_writer = profile._publication_writer_values(value)
    fields = store._WRITER_DIGEST_COLUMNS
    connection.execute(
        "INSERT INTO writer_epoch(" + ",".join((*fields, "row_digest")) + ") VALUES("
        + ",".join("?" for _ in range(len(fields) + 1)) + ")",
        (*[next_writer[key] for key in fields], store._writer_digest(next_writer)),
    )
    profile._append_introduction(connection, metadata, value, payload.sha256, source.tail)
    bridge.call("rhx_finalize", previous, successor)
    profile.verify_schema_contract(connection)
    return value
