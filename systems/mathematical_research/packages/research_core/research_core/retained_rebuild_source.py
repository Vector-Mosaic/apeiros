"""Resumable source-side extraction for a retained Store rebuild.

The caller owns the immutable, independently pinned source snapshot and the
target transaction.  This owner never commits, opens a Store, reads candidate
index facts, or changes scientific rows.  Its tables are construction state,
not a new source authority.  Cursor and output writes share the caller's
transaction, including across an interrupted/reopened extractor.

``max_bytes`` admits raw input rows and emitted UTF-8 blocks, not elapsed time
or total interpreter memory.  Existing canonical row authentication/projectors
are indivisible.  A row which does not fit is reported as pending work, not as
invalid scientific content.  Its practical runtime must be qualified by the
execution owner before admitting a larger unit.  No whole-history fallback is
hidden in such a unit.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import json
import sqlite3
import time
from typing import Any

from . import owner_content_access as access
from . import workspace_store as store
from .json_support import canonical_json_bytes, loads_strict_json_object
from .owner_content_projection import CHECKPOINT_PRESENCE_FIELDS, PROJECTION_FIELDS, SEARCH_FIELDS, current_checkpoint_fields
from .research_model import deep_thaw
from .workspace_schema import IdentityKind


_VERSION = 1
_SOURCE_KEYS = frozenset({
    "backup_root", "manifest_sha256", "database_sha256", "project_id",
    "project_commit", "root_digest", "transition_head_digest",
    "canonical_authority_digest", "captured_at",
})
_DDL = (
    "CREATE TABLE IF NOT EXISTS rebuild_source_state (singleton INTEGER PRIMARY KEY "
    "CHECK(singleton=1), version INTEGER NOT NULL, binding_json TEXT NOT NULL, "
    "state_json TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rebuild_source_journal (sequence_no INTEGER PRIMARY KEY, "
    "project_commit INTEGER NOT NULL UNIQUE, digest TEXT NOT NULL, row_json TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rebuild_source_origin (kind TEXT NOT NULL, identity TEXT NOT NULL, "
    "revision INTEGER NOT NULL, sequence_no INTEGER NOT NULL, project_commit INTEGER NOT NULL, "
    "row_binding_json TEXT, PRIMARY KEY(kind,identity,revision)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_source_auxiliary (table_name TEXT NOT NULL, "
    "primary_key_json TEXT NOT NULL, sequence_no INTEGER NOT NULL, project_commit INTEGER NOT NULL, "
    "reference_json TEXT NOT NULL, PRIMARY KEY(table_name,primary_key_json,sequence_no)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_source_selection (kind TEXT NOT NULL, identity TEXT NOT NULL, "
    "revision INTEGER NOT NULL, project_commit INTEGER NOT NULL, payload_digest TEXT, "
    "PRIMARY KEY(kind,identity,project_commit)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rebuild_source_selection_revision ON rebuild_source_selection(kind,identity,revision)",
    "CREATE INDEX IF NOT EXISTS rebuild_source_selection_commit ON rebuild_source_selection(project_commit,kind,identity)",
    "CREATE TABLE IF NOT EXISTS rebuild_source_capture_selection (kind TEXT NOT NULL, identity TEXT NOT NULL, "
    "variant TEXT NOT NULL, project_commit INTEGER NOT NULL, revision INTEGER NOT NULL, source_id INTEGER NOT NULL, "
    "PRIMARY KEY(kind,identity,variant,project_commit)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rebuild_source_auxiliary_sequence ON rebuild_source_auxiliary(sequence_no,table_name,primary_key_json)",
    "CREATE INDEX IF NOT EXISTS rebuild_source_origin_commit ON rebuild_source_origin(project_commit,kind,identity,revision)",
    "CREATE TABLE IF NOT EXISTS rebuild_source_retirement (kind TEXT NOT NULL, identity TEXT NOT NULL, "
    "revision INTEGER NOT NULL, project_commit INTEGER NOT NULL, payload_digest TEXT, "
    "retirement_json TEXT NOT NULL, PRIMARY KEY(kind,identity,project_commit)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_source_item (source_id INTEGER PRIMARY KEY, "
    "project_id TEXT NOT NULL, mission_id TEXT NOT NULL, kind TEXT NOT NULL, identity TEXT NOT NULL, "
    "revision INTEGER NOT NULL, variant TEXT NOT NULL, current_at_cut INTEGER NOT NULL "
    "CHECK(current_at_cut IN (0,1)), metadata_json TEXT NOT NULL, metadata_sha256 TEXT NOT NULL, "
    "UNIQUE(project_id,mission_id,kind,identity,revision,variant))",
    "CREATE INDEX IF NOT EXISTS rebuild_source_item_selection ON rebuild_source_item(kind,identity,revision,source_id)",
    "CREATE TABLE IF NOT EXISTS rebuild_source_field (source_id INTEGER NOT NULL, field_no INTEGER NOT NULL, "
    "field_name TEXT NOT NULL, utf8 BLOB, byte_count INTEGER NOT NULL, sha256 TEXT NOT NULL, "
    "next_offset INTEGER NOT NULL DEFAULT 0, next_segment INTEGER NOT NULL DEFAULT 0, "
    "complete INTEGER NOT NULL DEFAULT 0 CHECK(complete IN (0,1)), "
    "PRIMARY KEY(source_id,field_no)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rebuild_source_pending_field ON rebuild_source_field "
    "(complete,source_id,field_no)",
    "CREATE TABLE IF NOT EXISTS rebuild_source_chunk (source_id INTEGER NOT NULL, field_no INTEGER NOT NULL, "
    "segment INTEGER NOT NULL, byte_offset INTEGER NOT NULL, utf8 BLOB NOT NULL, "
    "is_last INTEGER NOT NULL CHECK(is_last IN (0,1)), enqueue_no INTEGER NOT NULL UNIQUE, "
    "PRIMARY KEY(source_id,field_no,segment)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_source_run (receipt_sha256 TEXT PRIMARY KEY, receipt_json TEXT NOT NULL) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_source_ordinary (source_id INTEGER NOT NULL, scope TEXT NOT NULL, "
    "directory_json TEXT NOT NULL, posting_key_json TEXT NOT NULL, value_json TEXT NOT NULL, "
    "member INTEGER NOT NULL CHECK(member IN (0,1)), "
    "PRIMARY KEY(source_id,scope,directory_json,posting_key_json)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_source_exclusion (kind TEXT NOT NULL, identity TEXT NOT NULL, "
    "revision INTEGER NOT NULL, payload_digest TEXT NOT NULL, reason TEXT NOT NULL, "
    "PRIMARY KEY(kind,identity,revision)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_source_group (group_id INTEGER PRIMARY KEY, qualification_json TEXT NOT NULL, "
    "variants_json TEXT NOT NULL, presence_json TEXT NOT NULL, capture_json TEXT, descriptor_source_id INTEGER, "
    "UNIQUE(qualification_json,variants_json))",
    "CREATE UNIQUE INDEX IF NOT EXISTS rebuild_source_group_descriptor ON rebuild_source_group(descriptor_source_id) "
    "WHERE descriptor_source_id IS NOT NULL",
    "CREATE TABLE IF NOT EXISTS rebuild_source_group_item (source_id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL, variant TEXT NOT NULL)",
)


def _text(value: Any) -> str:
    return canonical_json_bytes(value).decode("utf-8")


def _natural(value: Any, label: str, *, positive: bool = False) -> int:
    if type(value) is not int or value < int(positive) or value > (1 << 63) - 1:
        raise ValueError(f"{label} must be an exact SQLite-domain integer")
    return value


def _digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError(f"{label} must be a SHA-256 digest")
    return value


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _retains_capture_descriptor(connection: sqlite3.Connection, source_id: int, field_no: int) -> bool:
    """The original Capture JSON is a later consumer's input, not folded text.

    The authenticated group owns this exact root-source binding. Other source
    fields are released after emission as before; no corpus lookup is involved.
    """
    if field_no != SEARCH_FIELDS.index("content"):
        return False
    row = connection.execute(
        "SELECT g.capture_json,i.kind,i.variant FROM rebuild_source_group g "
        "LEFT JOIN rebuild_source_item i ON i.source_id=g.descriptor_source_id "
        "WHERE g.descriptor_source_id=?", (source_id,)).fetchone()
    if row is None:
        return False
    if row[0] is None or tuple(row)[1:] != ("capture", "root"):
        raise store.WorkspaceIntegrityError("original Capture descriptor source binding differs")
    return True


class SourceGroupReader:
    """Read already-authenticated group inputs in a held construction snapshot."""

    def __init__(self, target_connection: sqlite3.Connection):
        self.target = target_connection

    def _require_transactions(self) -> None:
        if not self.target.in_transaction:
            raise ValueError("source group reader requires a held snapshot")

    def source_group_input(self, source_id: int, *, descriptor_reference: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Return the native group's metadata, never its complete source fields.

        The original raw Capture field, not folded lexical output, owns the
        descriptor bytes. Native block admission authenticates the supplied tree.
        """
        self._require_transactions()
        _natural(source_id, "source_id", positive=True)
        group = self.target.execute("SELECT g.group_id,g.qualification_json,g.variants_json,g.presence_json,"
            "g.capture_json,g.descriptor_source_id FROM rebuild_source_group g JOIN rebuild_source_group_item i "
            "ON i.group_id=g.group_id WHERE i.source_id=?", (source_id,)).fetchone()
        if group is None:
            raise ValueError("source group is not present in this construction")
        capture = None if group[4] is None else loads_strict_json_object(group[4])
        if capture is not None:
            if descriptor_reference is None:
                raise ValueError("root Capture group awaits its authenticated original-byte descriptor tree")
            field = self.target.execute("SELECT byte_count,sha256 FROM rebuild_source_field WHERE source_id=? AND field_no=2", (group[5],)).fetchone()
            if (field is None or descriptor_reference.get("type") != "json-value-v2"
                    or descriptor_reference.get("utf8_bytes") != field[0]
                    or descriptor_reference.get("sha256") != field[1]):
                raise store.WorkspaceIntegrityError("Capture descriptor reference differs from source-proved bytes")
            capture["descriptor"] = dict(descriptor_reference)
        elif descriptor_reference is not None:
            raise ValueError("only a root Capture group accepts a descriptor reference")
        return {"qualification": loads_strict_json_object(group[1]), "variants": json.loads(group[2]),
            "presence": loads_strict_json_object(group[3]), "capture": capture}

    def source_group_ids(self, source_id: int) -> dict[str, int]:
        """Map native group-header variants to stable physical source IDs."""
        self._require_transactions()
        _natural(source_id, "source_id", positive=True)
        return {str(variant): int(identity) for variant, identity in self.target.execute(
            "SELECT variant,source_id FROM rebuild_source_group_item WHERE group_id="
            "(SELECT group_id FROM rebuild_source_group_item WHERE source_id=?) ORDER BY variant", (source_id,))}


class SourceExtractor(SourceGroupReader):
    """One exact job's durable journal, source and field construction phases.

    ``binding`` is ``{request_sha256, source}``; the driver authenticates the
    complete request (including software/format) and the source file/manifest.
    Merely passing their digests here does not authenticate those files.
    ``step`` requires ``max_units`` and ``max_bytes``.  Optional
    ``deadline_monotonic`` / ``stop_requested`` are cooperative between units;
    neither interrupts canonical validation in the middle of a row.
    """

    def __init__(self, source_connection: sqlite3.Connection,
                 target_connection: sqlite3.Connection, binding: Mapping[str, Any], *,
                 field_chunk_bytes: int = 65536, hash_step: Callable | None = None):
        if source_connection is target_connection:
            raise ValueError("source and construction connections must be distinct")
        if source_connection.row_factory is not sqlite3.Row or target_connection.row_factory is not sqlite3.Row:
            raise ValueError("source authentication and construction require sqlite3.Row records")
        if set(binding) != {"request_sha256", "source"} or not isinstance(binding["source"], Mapping):
            raise ValueError("extractor requires one exact request/source binding")
        if set(binding["source"]) != _SOURCE_KEYS:
            raise ValueError("extractor source binding fields differ")
        _digest(binding["request_sha256"], "request_sha256")
        source_binding = binding["source"]
        for key in ("manifest_sha256", "database_sha256", "root_digest", "canonical_authority_digest"):
            _digest(source_binding[key], key)
        if source_binding["transition_head_digest"] is not None:
            _digest(source_binding["transition_head_digest"], "transition_head_digest")
        _natural(source_binding["project_commit"], "project_commit")
        for key in ("backup_root", "project_id", "captured_at"):
            if not isinstance(source_binding[key], str) or not source_binding[key]:
                raise ValueError(f"source binding {key} must be nonempty")
        self.source, self.target = source_connection, target_connection
        self.binding = json.loads(_text(binding))
        self.field_chunk_bytes = _natural(field_chunk_bytes, "field_chunk_bytes", positive=True)
        if self.field_chunk_bytes < 4:
            raise ValueError("field_chunk_bytes must fit one UTF-8 scalar (at least four bytes)")
        self.hash_step = hash_step
        self._columns: dict[str, tuple[str, ...]] = {}
        self._require_transactions()
        self._check_snapshot()
        # executescript would implicitly commit the caller's transaction.
        for statement in _DDL:
            self.target.execute(statement)
        existing = self.target.execute(
            "SELECT version,binding_json FROM rebuild_source_state WHERE singleton=1"
        ).fetchone()
        if existing is None:
            self.target.execute("INSERT INTO rebuild_source_state VALUES(1,?,?,?)", (
                _VERSION, _text(self.binding), _text({
                    "phase": "journals", "next_sequence": 1, "predecessor_digest": None,
                    "genesis_complete": False, "journal_prefix_complete": False, "source_authentication_complete": False,
                    "capture_complete": False, "kind_index": 0, "last_identity": "",
                    "last_revision": 0, "source_rows": 0, "physical_sources": 0,
                    "field_chunks": 0, "field_bytes": 0,
                }),
            ))
        elif existing[0] != _VERSION or existing[1] != _text(self.binding):
            raise ValueError("retained extractor checkpoint belongs to another request or version")

    def _require_transactions(self) -> None:
        if not self.source.in_transaction or not self.target.in_transaction:
            raise ValueError("source snapshot and caller construction transaction must be held")

    def _check_snapshot(self) -> None:
        observed = self.source.execute(
            "SELECT project_id,current_project_commit,current_root_digest,transition_head_digest,"
            "canonical_authority_digest FROM workspace_metadata WHERE singleton=1"
        ).fetchone()
        expected = self.binding["source"]
        wanted = tuple(expected[key] for key in (
            "project_id", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest"
        ))
        if observed is None or tuple(observed) != wanted:
            raise store.WorkspaceIntegrityError("extractor source snapshot differs from its pinned binding")
        commit = self.source.execute(
            "SELECT project_id,commit_no,root_digest,transition_head_digest,canonical_authority_digest "
            "FROM project_commit WHERE commit_no=?", (expected["project_commit"],)
        ).fetchone()
        if commit is None or tuple(commit) != wanted:
            raise store.WorkspaceIntegrityError("extractor source tail differs from its project commit")

    def _load_state(self) -> dict[str, Any]:
        row = self.target.execute("SELECT state_json FROM rebuild_source_state WHERE singleton=1").fetchone()
        if row is None:
            raise store.WorkspaceIntegrityError("retained extractor lost its durable cursor")
        state = loads_strict_json_object(row[0])
        counters = {"next_sequence", "kind_index", "last_revision", "source_rows", "physical_sources", "field_chunks", "field_bytes"}
        flags = {"genesis_complete", "journal_prefix_complete", "source_authentication_complete", "capture_complete"}
        if (set(state) != counters | flags | {"phase", "predecessor_digest", "last_identity"}
                or any(type(state[key]) is not int or state[key] < 0 for key in counters)
                or state["next_sequence"] < 1
                or any(type(state[key]) is not bool for key in flags)
                or not isinstance(state["last_identity"], str)
                or state["phase"] not in {"journals", "source_authentication", "captures", "sources", "final_fields", "complete"}):
            raise store.WorkspaceIntegrityError("retained extractor cursor shape is invalid")
        endpoint = self.target.execute("SELECT sequence_no,digest FROM rebuild_source_journal ORDER BY sequence_no DESC LIMIT 1").fetchone()
        expected = (0, None) if endpoint is None else tuple(endpoint)
        if expected != (state["next_sequence"] - 1, state["predecessor_digest"]):
            raise store.WorkspaceIntegrityError("retained extractor cursor has no matching authenticated prefix")
        return state

    def _save_state(self, state: Mapping[str, Any]) -> None:
        self.target.execute("UPDATE rebuild_source_state SET state_json=? WHERE singleton=1", (_text(state),))

    def _row_size(self, table: str, where: str, parameters: tuple) -> int | None:
        columns = self._columns.get(table)
        if columns is None:
            columns = tuple(str(row[1]) for row in self.source.execute(f"PRAGMA table_info({_quote(table)})"))
            if not columns:
                raise store.WorkspaceIntegrityError("source extraction table is absent")
            self._columns[table] = columns
        expression = "+".join(f"coalesce(length(CAST({_quote(column)} AS BLOB)),0)" for column in columns)
        row = self.source.execute(f"SELECT {expression} FROM {_quote(table)} WHERE {where}", parameters).fetchone()
        return None if row is None else int(row[0])

    def _journal(self, state: dict[str, Any], available_bytes: int) -> tuple[int, int | None]:
        if not state["genesis_complete"]:
            minimum = self.source.execute("SELECT commit_no FROM project_commit ORDER BY commit_no LIMIT 1").fetchone()
            size = self._row_size("project_commit", "commit_no=0", ())
            if minimum is None or minimum[0] != 0 or size is None:
                raise store.WorkspaceIntegrityError("source commit history has no exact genesis")
            if size > available_bytes:
                return 0, size
            store._validated_commit_envelope(self.source, project_id=self.binding["source"]["project_id"],
                commit_no=0, _validate_root6_generation=False)
            state["genesis_complete"] = True
            return size, None
        sequence = state["next_sequence"]
        if sequence == self.binding["source"]["project_commit"] + 1:
            endpoint = self.source.execute("SELECT sequence_no FROM transition_journal ORDER BY sequence_no DESC LIMIT 1").fetchone()
            last = 0 if endpoint is None else int(endpoint[0])
            last_commit = self.source.execute("SELECT commit_no FROM project_commit ORDER BY commit_no DESC LIMIT 1").fetchone()
            if (last != sequence - 1
                    or last_commit is None or last_commit[0] != sequence - 1
                    or state["predecessor_digest"] != self.binding["source"]["transition_head_digest"]):
                raise store.WorkspaceIntegrityError("source journal prefix does not reach its exact pinned tail")
            for direction in ("ASC", "DESC"):
                result = self.source.execute(f"SELECT project_commit_no FROM command_result ORDER BY project_commit_no {direction} LIMIT 1").fetchone()
                if result is not None and not 1 <= result[0] < sequence:
                    raise store.WorkspaceIntegrityError("source result lies outside authenticated commit history")
            state.update(phase="source_authentication", journal_prefix_complete=True)
            return 0, None
        size = self._row_size("transition_journal", "sequence_no=?", (sequence,))
        if size is None:
            # Do not mistake an internal gap for a completed authenticated prefix.
            raise store.WorkspaceIntegrityError("source journal prefix does not reach its exact pinned tail")
        # Admit the entire fixed exact-envelope unit before the canonical helper
        # materializes any command result.  It never validates whole history.
        writer = self.source.execute("SELECT writer_epoch FROM transition_journal WHERE sequence_no=?", (sequence,)).fetchone()[0]
        if len(tuple(self.source.execute("SELECT 1 FROM command_result WHERE project_commit_no=? LIMIT 2", (sequence,)))) != 1:
            raise store.WorkspaceIntegrityError("source commit requires one exact command result")
        for table, where, parameters in (
                ("project_commit", "commit_no=?", (sequence,)),
                ("project_commit", "commit_no=?", (sequence - 1,)),
                ("command_result", "project_commit_no=?", (sequence,)),
                ("writer_epoch", "epoch=?", (writer,))):
            row_bytes = self._row_size(table, where, parameters)
            if row_bytes is None:
                raise store.WorkspaceIntegrityError("source command envelope is incomplete")
            size += row_bytes
        if size > available_bytes:
            return 0, size
        cursor = self.source.execute("SELECT * FROM transition_journal WHERE sequence_no=?", (sequence,))
        row = cursor.fetchone()
        values = {description[0]: row[index] for index, description in enumerate(cursor.description)}
        journal = store._validated_transition_journal_row(values,
            project_id=self.binding["source"]["project_id"], expected_sequence=sequence,
            predecessor_digest=state["predecessor_digest"])
        envelope = store._validated_commit_envelope(self.source, project_id=self.binding["source"]["project_id"],
            commit_no=sequence, _validate_root6_generation=False)
        if envelope is None or envelope.row["digest_sha256"] != values["digest_sha256"]:
            raise store.WorkspaceIntegrityError("source journal differs from its exact command envelope")
        commit = _natural(values["project_commit_no"], "journal project commit", positive=True)
        if commit != sequence or commit > self.binding["source"]["project_commit"]:
            raise store.WorkspaceIntegrityError("source journal project commits are not contiguous at the pinned cut")
        self.target.execute("INSERT INTO rebuild_source_journal VALUES(?,?,?,?)", (
            sequence, commit, values["digest_sha256"], _text(values),
        ))
        for reference in journal.changed_heads:
            parsed = store._parse_journal_revision_reference(reference)
            kind, identity, revision = parsed.object_id.kind.value, parsed.object_id.value, parsed.revision
            binding = None if journal.changed_head_rows_by_reference is None else journal.changed_head_rows_by_reference[reference]
            self.target.execute("INSERT INTO rebuild_source_origin VALUES(?,?,?,?,?,?)", (
                kind, identity, revision, sequence, commit, None if binding is None else _text(binding),
            ))
            self.target.execute("INSERT INTO rebuild_source_selection VALUES(?,?,?,?,?)", (
                kind, identity, revision, commit, None if binding is None else binding["payload_digest"],
            ))
        for reference in journal.auxiliary_writes:
            self.target.execute("INSERT INTO rebuild_source_auxiliary VALUES(?,?,?,?,?)", (
                reference["table"], _text(reference["primary_key"]), sequence, commit, _text(reference),
            ))
        for advance in journal.evidence_head_advances:
            if set(advance) != {"evidence_id", "target_revision", "target_payload_digest", "expected_revision", "expected_payload_digest"}:
                raise store.WorkspaceIntegrityError("Evidence selection advance has an invalid closed shape")
            if advance["expected_revision"] is not None:
                _natural(advance["expected_revision"], "Evidence predecessor revision", positive=True)
            store.EvidenceHeadAdvance(**advance)
            revision = _natural(advance["target_revision"], "Evidence selected revision", positive=True)
            digest = _digest(advance["target_payload_digest"], "Evidence selected payload")
            self.target.execute("INSERT INTO rebuild_source_selection VALUES(?,?,?,?,?)", (
                "evidence", advance["evidence_id"], revision, commit, digest,
            ))
        if values["command_kind"] == store._ROOT5_AUXILIARY_CUTOVER_COMMAND_KIND:
            authorization = loads_strict_json_object(values["authorization_json"])
            retired = store._root5_cutover_retired_typed_heads(authorization)
            for (kind, identity), (revision, digest) in retired.items():
                record = {"kind": kind.value, "object_id": identity, "revision": revision, "payload_digest": digest}
                self.target.execute("INSERT INTO rebuild_source_retirement VALUES(?,?,?,?,?,?)", (
                    kind.value, identity, revision, commit, digest, _text(record),
                ))
        state.update(next_sequence=sequence + 1, predecessor_digest=values["digest_sha256"])
        return size, None

    def _emit_source(self, source: access.SourceProjection, *, current: bool) -> tuple[int, ...]:
        if source.project_id != self.binding["source"]["project_id"] or source.origin_commit > self.binding["source"]["project_commit"]:
            raise store.WorkspaceIntegrityError("authenticated source escaped the pinned extraction scope")
        ids = []
        variant_ids = {}
        for variant, fields in source.fields.items():
            metadata = {"project_id": source.project_id, "mission_id": source.mission_id,
                "kind": source.kind, "identity": source.identity, "revision": source.revision,
                "variant": variant, "reference": source.reference, "handle": source.handle,
                "payload_digest": source.payload_digest, "origin_commit": source.origin_commit,
                "source_origin_commit": source.source_origin_commit,
                "selected_at_commit": source.selected_at_commit, "retired_at_commit": source.retired_at_commit,
                "inventory_metadata": deep_thaw(source.inventory_metadata)}
            encoded = _text(metadata)
            key = (source.project_id, source.mission_id, source.kind, source.identity, source.revision, variant)
            existing = self.target.execute(
                "SELECT source_id,metadata_json FROM rebuild_source_item WHERE project_id=? AND mission_id=? "
                "AND kind=? AND identity=? AND revision=? AND variant=?", key,
            ).fetchone()
            if existing is None:
                cursor = self.target.execute(
                    "INSERT INTO rebuild_source_item(project_id,mission_id,kind,identity,revision,variant,"
                    "current_at_cut,metadata_json,metadata_sha256) VALUES(?,?,?,?,?,?,?,?,?)",
                    (*key, int(current), encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()),
                )
                source_id = cursor.lastrowid
                for field_no, name in enumerate(SEARCH_FIELDS):
                    value = fields[name].encode("utf-8")
                    self.target.execute("INSERT INTO rebuild_source_field "
                        "(source_id,field_no,field_name,utf8,byte_count,sha256) VALUES(?,?,?,?,?,?)",
                        (source_id, field_no, name, value, len(value), hashlib.sha256(value).hexdigest()))
            else:
                source_id = int(existing[0])
                if existing[1] != encoded:
                    raise store.WorkspaceIntegrityError("qualified source identity has conflicting metadata")
                for field_no, name in enumerate(SEARCH_FIELDS):
                    value = fields[name].encode("utf-8")
                    saved = self.target.execute("SELECT byte_count,sha256 FROM rebuild_source_field WHERE source_id=? AND field_no=?",
                        (source_id, field_no)).fetchone()
                    if saved is None or tuple(saved) != (len(value), hashlib.sha256(value).hexdigest()):
                        raise store.WorkspaceIntegrityError("qualified source identity has conflicting fields")
                if current:
                    self.target.execute("UPDATE rebuild_source_item SET current_at_cut=1 WHERE source_id=?", (source_id,))
            ids.append(int(source_id))
            variant_ids[variant] = int(source_id)
        # Preserve both immutable scope-shaped arrays for future native saves;
        # actual membership at the pinned cut is a separate fact.
        for scope in ("retained_history", "current_at_cut"):
            for directory, posting in access.source_descriptor_entries(source, scope):
                variant = ("root" if "root" in variant_ids else sorted(variant_ids)[0]) if directory[0] == "current_field_presence" else directory[4]
                source_id = variant_ids[variant]
                key = (source_id, scope, _text(directory), _text(posting.key))
                value = _text(posting.to_mapping())
                previous = self.target.execute("SELECT value_json FROM rebuild_source_ordinary "
                    "WHERE source_id=? AND scope=? AND directory_json=? AND posting_key_json=?", key).fetchone()
                if previous is not None and previous[0] != value:
                    raise store.WorkspaceIntegrityError("qualified source ordinary membership conflicts")
                member = int(scope == "retained_history" or current)
                self.target.execute("INSERT OR IGNORE INTO rebuild_source_ordinary VALUES(?,?,?,?,?,?)", (*key, value, member))
                if member:
                    self.target.execute("UPDATE rebuild_source_ordinary SET member=1 "
                        "WHERE source_id=? AND scope=? AND directory_json=? AND posting_key_json=?", key)
        qualification = {name: getattr(source, name) for name in (
            "project_id", "mission_id", "kind", "identity", "revision", "payload_digest", "origin_commit",
            "source_origin_commit", "selected_at_commit", "retired_at_commit",
        )}
        present = current_checkpoint_fields(source.kind, source.document)
        presence = {name: name in present for name in CHECKPOINT_PRESENCE_FIELDS.get(source.kind, ())}
        capture, descriptor_source_id = None, None
        if source.kind == "capture" and "root" in source.fields:
            descriptor = source.inventory_metadata["capture_descriptor"]
            # Native lexical preparation folds text.  Only this original raw
            # field is byte-identical to the authenticated JSON descriptor.
            if source.fields["root"]["content"].encode("utf-8") != canonical_json_bytes(descriptor):
                raise store.WorkspaceIntegrityError("root Capture field differs from its canonical descriptor bytes")
            capture = {name: descriptor[name] for name in ("id", "origin_epoch_id", "capture_kind")}
            descriptor_source_id = variant_ids["root"]
        group_key = (_text(qualification), _text(sorted(variant_ids)))
        group_values = (_text(presence), None if capture is None else _text(capture), descriptor_source_id)
        group = self.target.execute("SELECT group_id,presence_json,capture_json,descriptor_source_id FROM rebuild_source_group "
            "WHERE qualification_json=? AND variants_json=?", group_key).fetchone()
        if group is None:
            group_id = self.target.execute("INSERT INTO rebuild_source_group "
                "(qualification_json,variants_json,presence_json,capture_json,descriptor_source_id) VALUES(?,?,?,?,?)",
                (*group_key, *group_values)).lastrowid
        else:
            group_id = int(group[0])
            if tuple(group)[1:] != group_values:
                raise store.WorkspaceIntegrityError("source group qualification has conflicting projection facts")
        for variant, source_id in variant_ids.items():
            self.target.execute("INSERT OR IGNORE INTO rebuild_source_group_item VALUES(?,?,?)", (source_id, group_id, variant))
            if source.kind in {"capture", "capture-artifact"}:
                # The authenticated replay emits immutable custody once and a
                # root occurrence only on an actual descriptor change.  Keep
                # those lane-specific raw selections, not inferred intervals.
                key = (source.kind, source.identity, variant, source.origin_commit)
                previous = self.target.execute("SELECT revision,source_id FROM rebuild_source_capture_selection "
                    "WHERE kind=? AND identity=? AND variant=? AND project_commit=?", key).fetchone()
                if previous is not None and tuple(previous) != (source.revision, source_id):
                    raise store.WorkspaceIntegrityError("Capture occurrence selection has conflicting source targets")
                self.target.execute("INSERT OR IGNORE INTO rebuild_source_capture_selection VALUES(?,?,?,?,?,?)",
                    (*key, source.revision, source_id))
        return tuple(ids)

    def ready_chunks(self, budget: Mapping[str, Any]) -> dict[str, Any]:
        """Read a bounded queue prefix without advancing its acknowledgment.

        Bytes are scientific projected text, not safe operator progress.  The
        driver writes/fsyncs an immutable run before acknowledging this exact
        prefix.  It must not put this result in ordinary logs/status receipts.
        """
        self._require_transactions()
        if set(budget) != {"max_units", "max_bytes"}:
            raise ValueError("chunk read requires max_units and max_bytes")
        units = _natural(budget["max_units"], "max_units", positive=True)
        available = _natural(budget["max_bytes"], "max_bytes", positive=True)
        chunks, used = [], 0
        for source_id, field, segment, offset, size, last in self.target.execute(
                "SELECT source_id,field_no,segment,byte_offset,length(utf8),is_last FROM rebuild_source_chunk "
                "ORDER BY enqueue_no LIMIT ?", (units,)):
            if used + size > available:
                return {"chunks": chunks, "bytes": used, "required_bytes": size if not chunks else 0}
            raw = self.target.execute("SELECT utf8 FROM rebuild_source_chunk WHERE source_id=? AND field_no=? AND segment=?",
                (source_id, field, segment)).fetchone()[0]
            chunks.append({"source_id": source_id, "field": field, "segment": segment,
                "offset": offset, "end": offset + size, "utf8": raw, "is_last": bool(last)})
            used += size
        return {"chunks": chunks, "bytes": used, "required_bytes": 0}

    def acknowledge_chunks(self, chunks: list[Mapping[str, Any]], *, run_reference: Mapping[str, Any]) -> str:
        """Persist the caller's fsynced immutable-run reference and dequeue.

        This does not perform or certify fsync, file authentication, publication,
        or atomicity with another database.  The caller owns those operations.
        Exact retry is idempotent; another run or a non-prefix selection is not.
        """
        if not isinstance(run_reference, Mapping) or not run_reference:
            raise ValueError("acknowledgment requires a nonempty immutable-run reference and prefix")
        return self._acknowledge(chunks, {"kind": "immutable_run", "reference": run_reference})

    def acknowledge_consumed(self, chunks: list[Mapping[str, Any]], *, consumer_reference: Mapping[str, Any]) -> str:
        """Acknowledge facts already persisted in this SAME working transaction.

        The independent verifier uses this after writing its facts/cursor on
        ``self.target``.  The caller must not use it for another connection or
        for in-memory work: neither survives this transaction's rollback or
        commit as one unit.  No redundant run file is required for this lane.
        """
        if not isinstance(consumer_reference, Mapping) or not consumer_reference:
            raise ValueError("same-transaction acknowledgment requires its durable consumer reference")
        return self._acknowledge(chunks, {"kind": "same_transaction_sqlite", "reference": consumer_reference})

    def _acknowledge(self, chunks: list[Mapping[str, Any]], retention_reference: Mapping[str, Any]) -> str:
        self._require_transactions()
        if not chunks:
            raise ValueError("acknowledgment requires a nonempty exact prefix")
        identities = []
        for item in chunks:
            if set(item) != {"source_id", "field", "segment", "offset", "end", "utf8", "is_last"}:
                raise ValueError("chunk acknowledgment fields differ")
            for key in ("source_id", "field", "segment", "offset", "end"):
                _natural(item[key], key, positive=key == "source_id")
            if (type(item["utf8"]) is not bytes or type(item["is_last"]) is not bool
                    or item["end"] - item["offset"] != len(item["utf8"])):
                raise ValueError("chunk acknowledgment has inconsistent bytes")
            identities.append({key: value for key, value in item.items() if key != "utf8"}
                | {"sha256": hashlib.sha256(item["utf8"]).hexdigest()})
        receipt = _text({"request_sha256": self.binding["request_sha256"], "retention": retention_reference,
            "chunks": identities})
        digest = hashlib.sha256(receipt.encode("utf-8")).hexdigest()
        prior = self.target.execute("SELECT receipt_json FROM rebuild_source_run WHERE receipt_sha256=?", (digest,)).fetchone()
        if prior is not None:
            if prior[0] != receipt:
                raise store.WorkspaceIntegrityError("immutable-run receipt digest conflicts")
            return digest
        expected = self.ready_chunks({"max_units": len(chunks), "max_bytes": max(1, sum(len(item["utf8"]) for item in chunks))})["chunks"]
        if expected != chunks:
            raise store.WorkspaceIntegrityError("immutable-run acknowledgment does not match the exact queued prefix")
        self.target.execute("SAVEPOINT retained_source_ack")
        try:
            self.target.execute("INSERT INTO rebuild_source_run VALUES(?,?)", (digest, receipt))
            for item in chunks:
                self.target.execute("DELETE FROM rebuild_source_chunk WHERE source_id=? AND field_no=? AND segment=?",
                    (item["source_id"], item["field"], item["segment"]))
            self.target.execute("RELEASE retained_source_ack")
        except BaseException:
            self.target.execute("ROLLBACK TO retained_source_ack")
            self.target.execute("RELEASE retained_source_ack")
            raise
        return digest

    def _field_block(self, state: dict[str, Any], available_bytes: int) -> tuple[bool, int, int | None]:
        row = self.target.execute("SELECT f.source_id,f.field_no,f.byte_count,f.next_offset,f.next_segment "
            "FROM rebuild_source_field f WHERE f.complete=0 AND NOT EXISTS "
            "(SELECT 1 FROM rebuild_source_chunk c WHERE c.source_id=f.source_id AND c.field_no=f.field_no) "
            "ORDER BY f.source_id,f.field_no LIMIT 1").fetchone()
        if row is None:
            return False, 0, None
        source_id, field_no, total, offset, segment = map(int, row)
        if not 0 <= offset <= total or segment < 0:
            raise store.WorkspaceIntegrityError("field emission cursor is invalid")
        size = min(self.field_chunk_bytes, available_bytes, total - offset)
        if total > offset and size == 0:
            return True, 0, 1
        if total == 0:
            # SQLite's empty-BLOB substr can return NULL. An actual retained
            # empty BLOB still emits one final chunk; missing bytes do not.
            retained = self.target.execute("SELECT typeof(utf8),length(utf8) FROM rebuild_source_field "
                "WHERE source_id=? AND field_no=?", (source_id, field_no)).fetchone()
            raw = b"" if offset == segment == 0 and retained is not None and tuple(retained) == ("blob", 0) else None
        else:
            raw = self.target.execute("SELECT substr(utf8,?,?) FROM rebuild_source_field WHERE source_id=? AND field_no=?",
                (offset + 1, size, source_id, field_no)).fetchone()[0]
        if raw is None or len(raw) != size:
            raise store.WorkspaceIntegrityError("field emission lost its retained UTF-8 bytes")
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.reason != "unexpected end of data" or exc.end != len(raw):
                raise store.WorkspaceIntegrityError("retained field is not UTF-8") from exc
            raw = raw[:exc.start]
            if not raw:
                return True, 0, min(4, total - offset)
        last = offset + len(raw) == total
        release = last and not _retains_capture_descriptor(self.target, source_id, field_no)
        self.target.execute("INSERT INTO rebuild_source_chunk VALUES(?,?,?,?,?,?,?)",
            (source_id, field_no, segment, offset, raw, int(last), state["field_chunks"] + 1))
        self.target.execute("UPDATE rebuild_source_field SET next_offset=?,next_segment=?,complete=?,"
            "utf8=CASE WHEN ? THEN NULL ELSE utf8 END WHERE source_id=? AND field_no=?",
            (offset + len(raw), segment + 1, int(last), int(release), source_id, field_no))
        state["field_chunks"] += 1
        state["field_bytes"] += len(raw)
        return True, len(raw), None

    @staticmethod
    def _source_tables() -> tuple[tuple[str, str, str], ...]:
        tables = []
        for kind in PROJECTION_FIELDS["root"]:
            if kind == "capture":
                continue
            if kind == "evidence":
                table, column = "evidence_item_revision", "evidence_id"
            elif kind == "capture-annotation":
                table, column = "capture_scope_annotation_revision", "annotation_id"
            else:
                table, _head = store._REVISION_TABLES[IdentityKind(kind)]
                column = "object_id"
            tables.append((kind, table, column))
        return tuple(tables)

    def _source_row(self, state: dict[str, Any], available_bytes: int, authentication: Any) -> tuple[int, int | None]:
        tables = self._source_tables()
        if state["kind_index"] == len(tables):
            state["phase"] = "final_fields"
            return 0, None
        kind, table, column = tables[state["kind_index"]]
        key = self.source.execute(f"SELECT {_quote(column)},revision FROM {_quote(table)} "
            f"WHERE ({_quote(column)},revision)>(?,?) ORDER BY {_quote(column)},revision LIMIT 1",
            (state["last_identity"], state["last_revision"])).fetchone()
        if key is None:
            state.update(kind_index=state["kind_index"] + 1, last_identity="", last_revision=0)
            return 0, None
        identity, revision = str(key[0]), int(key[1])
        where, parameters = f"{_quote(column)}=? AND revision=?", (identity, revision)
        size = self._row_size(table, where, parameters)
        if size is None:
            raise store.WorkspaceIntegrityError("source row disappeared within its immutable snapshot")
        size = max(size, authentication.source_unit_bytes(kind, identity, revision))
        if size > available_bytes:
            return 0, size
        cursor = self.source.execute(f"SELECT * FROM {_quote(table)} WHERE {where}", parameters)
        raw = cursor.fetchone()
        row = {description[0]: raw[index] for index, description in enumerate(cursor.description)}
        projected = authentication.authenticate_source(kind, row)
        if projected is not None:
            # Genesis typed rows have no journal, and annotation selection is
            # authenticated through auxiliary revision/head writes, not through
            # changed_heads.  Preserve those exact selections too.  These facts
            # close only when extraction completes, not at journal-prefix end.
            if kind != "evidence":
                selected = projected.selected_at_commit
                if selected != projected.origin_commit:
                    raise store.WorkspaceIntegrityError("non-Evidence selection differs from its authenticated origin")
                prior = self.target.execute("SELECT revision,payload_digest FROM rebuild_source_selection "
                    "WHERE kind=? AND identity=? AND project_commit=?", (kind, identity, selected)).fetchone()
                if prior is None:
                    if selected != 0 and kind != "capture-annotation":
                        raise store.WorkspaceIntegrityError("typed source lost its exact journal selection")
                    lineage = None if kind == "capture-annotation" else self.target.execute(
                        "SELECT headless FROM rebuild_auth_lineage WHERE kind=? AND identity=?", (kind, identity)).fetchone()
                    if kind != "capture-annotation" and lineage is None:
                        raise store.WorkspaceIntegrityError("genesis source lost its authenticated lineage")
                    # A retained headless Strategy is not evidence of a genesis
                    # head.  Keep only its real journal selections; never invent
                    # a selection or retirement to force a temporal endpoint.
                    if lineage is None or not lineage[0]:
                        self.target.execute("INSERT INTO rebuild_source_selection VALUES(?,?,?,?,?)",
                            (kind, identity, revision, selected, row["payload_digest"]))
                elif prior[0] != revision or prior[1] not in (None, row["payload_digest"]):
                    raise store.WorkspaceIntegrityError("source differs from its authenticated selection")
            # Completed authentication has already closed these exact heads.
            # Last historical selection alone does not imply a current head:
            # retained pre-cutover Strategy lineages may be headless.
            head_table = ("evidence_item_head" if kind == "evidence" else
                "capture_scope_annotation_head" if kind == "capture-annotation" else
                store._REVISION_TABLES[IdentityKind(kind)][1])
            head = self.source.execute(f"SELECT revision,payload_digest FROM {_quote(head_table)} "
                f"WHERE {_quote(column)}=?", (identity,)).fetchone()
            current = head is not None and tuple(head) == (revision, row["payload_digest"])
            self._emit_source(projected, current=current)
        else:
            if kind != "evidence":
                raise store.WorkspaceIntegrityError("only canonical recovery-internal Evidence may omit a search projection")
            self.target.execute("INSERT INTO rebuild_source_exclusion VALUES(?,?,?,?,?)", (
                kind, identity, revision, row["payload_digest"], "canonical_projection_not_searchable",
            ))
        state.update(last_identity=identity, last_revision=revision, source_rows=state["source_rows"] + 1)
        return size, None

    def step(self, budget: Mapping[str, Any]) -> dict[str, Any]:
        """Advance bounded admitted units; returned progress contains no content."""
        self._require_transactions()
        self._check_snapshot()
        if set(budget) - {"max_units", "max_bytes", "deadline_monotonic", "stop_requested"}:
            raise ValueError("unknown source extraction budget field")
        max_units = _natural(budget["max_units"], "max_units", positive=True)
        max_bytes = _natural(budget["max_bytes"], "max_bytes", positive=True)
        deadline, stopped = budget.get("deadline_monotonic"), budget.get("stop_requested")
        if deadline is not None and (type(deadline) not in (int, float) or not 0 < deadline < float("inf")):
            raise ValueError("deadline_monotonic must be finite and positive")
        if stopped is not None and not callable(stopped):
            raise ValueError("stop_requested must be callable")
        state = self._load_state()
        units = byte_count = 0
        pending: dict[str, Any] = {}
        queued_units, queued_bytes = map(int, self.target.execute(
            "SELECT count(*),coalesce(sum(length(utf8)),0) FROM rebuild_source_chunk").fetchone())
        self.target.execute("SAVEPOINT retained_source_step")
        try:
            while units < max_units and byte_count < max_bytes and state["phase"] != "complete":
                if queued_units >= max_units or queued_bytes >= max_bytes:
                    pending["queue_budget_reached"] = True
                    break
                if (deadline is not None and time.monotonic() >= deadline) or (stopped is not None and stopped()):
                    pending["stopped"] = True
                    break
                present, emitted, required = self._field_block(state, min(max_bytes - byte_count, max_bytes - queued_bytes))
                if present:
                    if required is not None:
                        pending.update(required_bytes=required, pending_unit="field_utf8_scalar")
                        break
                    units += 1
                    byte_count += emitted
                    queued_units += 1
                    queued_bytes += emitted
                    continue
                phase = state["phase"]
                if phase == "journals":
                    consumed, required = self._journal(state, max_bytes - byte_count)
                elif phase in {"source_authentication", "sources"}:
                    from .retained_rebuild_auth import RetainedSourceAuthentication
                    authentication = RetainedSourceAuthentication(self.source, self.target, self.binding, hash_step=self.hash_step)
                    if phase == "source_authentication":
                        self._save_state(state)
                        result = authentication.step({**budget, "max_units": max_units - units, "max_bytes": max_bytes - byte_count})
                        units += result["units"]
                        byte_count += result["bytes"]
                        if result["complete"]:
                            state.update(phase="captures", source_authentication_complete=True)
                        else:
                            pending["source_authentication"] = result
                            break
                        continue
                    consumed, required = self._source_row(state, max_bytes - byte_count, authentication)
                elif phase == "captures":
                    from .retained_rebuild_capture import CaptureReplay
                    self._save_state(state)
                    replay = CaptureReplay(self.source, self.target, self.binding, emit_source=self._emit_source)
                    result = replay.step({**budget, "max_units": max_units - units, "max_bytes": max_bytes - byte_count})
                    units += result["units"]
                    byte_count += result["bytes"]
                    # Include the final actual replay call too; dropping its
                    # report would undercount durable within-journal progress.
                    pending["capture_replay"] = result
                    if result["complete"]:
                        state.update(phase="sources", capture_complete=True)
                    else:
                        break
                    continue
                elif phase == "final_fields":
                    if queued_units:
                        break
                    state["phase"] = "complete"
                    break
                else:
                    raise store.WorkspaceIntegrityError("source extraction checkpoint phase is unknown")
                if required is not None:
                    pending.update(required_bytes=required, pending_unit="indivisible_canonical_row")
                    break
                units += 1
                byte_count += consumed
            # max(source_id) is a primary-key endpoint, never an output scan.
            endpoint = self.target.execute("SELECT source_id FROM rebuild_source_item ORDER BY source_id DESC LIMIT 1").fetchone()
            state["physical_sources"] = 0 if endpoint is None else int(endpoint[0])
            self._save_state(state)
            self.target.execute("RELEASE retained_source_step")
        except BaseException:
            self.target.execute("ROLLBACK TO retained_source_step")
            self.target.execute("RELEASE retained_source_step")
            raise
        return {"phase": state["phase"], "complete": state["phase"] == "complete", "units": units, "bytes": byte_count,
            "authenticated_journal_prefix": state["next_sequence"] - 1,
            "journal_total": self.binding["source"]["project_commit"],
            "journal_prefix_complete": state["journal_prefix_complete"],
            "source_authentication_complete": state["source_authentication_complete"],
            "capture_complete": state["capture_complete"], "source_rows": state["source_rows"],
            "physical_sources": state["physical_sources"], "field_chunks": state["field_chunks"],
            "field_bytes": state["field_bytes"], **pending,
            "ready_chunks": self.target.execute("SELECT 1 FROM rebuild_source_chunk LIMIT 1").fetchone() is not None}
