"""Exact, bounded source-cut deltas for a private retained migration shadow.

The source is an admitted immutable serial snapshot. This owner never writes it,
replays a scientific command, or commits the target. The catch-up owner binds the
source endpoint/seed and commits each native successor with its durable cursor.
Limits describe a separately qualified unit envelope, not a runtime estimate.
"""
from __future__ import annotations

from dataclasses import replace
from contextlib import nullcontext
from collections import OrderedDict
import hashlib
import json
import sys
import time
from collections.abc import Mapping

from . import owner_content_access as access
from . import owner_content_capture as capture
from . import workspace_store as store
from .json_support import canonical_json_bytes
from .owner_content_index import inventory_directory_key
from .workspace_schema import _is_read_only_workspace_snapshot


CONTRACT = "rhx.retained-migration-delta.v1"
LIMIT_KEYS = frozenset({"journal_bytes", "journal_items", "affected_owners", "source_bytes",
                        "projection_bytes", "source_fields", "scope_actions"})
_ACTIONS = ("removed_current", "removed_retained", "added_current", "added_retained")
_RELEVANT = frozenset({"raw_capture", "raw_capture_artifact", "executive_epoch_event",
    "continuation_checkpoint", "evidence_item_revision", "evidence_blob",
    "evidence_capture_source", "capture_scope_annotation_revision"})


class DeltaAdmissionError(ValueError):
    """The cut is outside its explicit admitted work envelope; no target writes."""


class SourceCache:
    """Bounded immutable projections, scoped to one admitted source connection.

    This is only an optimization. Per-cut logical work and plan digests do not
    depend on cache residency; no mutable target state or history is cached.
    """
    def __init__(self, source, *, max_bytes=64 * 1024 * 1024):
        _require(_immutable_source(source), "cache requires immutable readonly source")
        if type(max_bytes) is not int or not 1 <= max_bytes <= 64 * 1024 * 1024:
            raise ValueError("source cache bound must be 1..64MiB")
        self.source, self.max_bytes = source, max_bytes
        self.entries, self.bytes = OrderedDict(), 0
        self.schema = None

    def get(self, key):
        item = self.entries.get(key)
        if item is not None:
            self.entries.move_to_end(key)
            return item[0]
        return None

    def put(self, key, value, *, poll=None):
        # Charge the actual immutable object graph, including containers and
        # strings, instead of assuming a JSON byte count bounds Python memory.
        charge, seen, pending = 4096, set(), list(vars(value).values())
        while pending:
            item = pending.pop()
            if id(item) in seen:
                continue
            seen.add(id(item))
            charge += sys.getsizeof(item)
            if isinstance(item, Mapping):
                charge += 64 * len(item)  # backing dictionary of frozen mappings
                pending.extend(item.keys())
                pending.extend(item.values())
            elif isinstance(item, (tuple, list)):
                pending.extend(item)
            if poll is not None and len(seen) % 256 == 0:
                poll()
        if charge > self.max_bytes:
            return
        old = self.entries.pop(key, None)
        if old is not None:
            self.bytes -= old[1]
        while self.entries and (self.bytes + charge > self.max_bytes or len(self.entries) >= 1024):
            self.bytes -= self.entries.popitem(last=False)[1][1]
        self.entries[key] = (value, charge)
        self.bytes += charge


def _require(value, message):
    if not value:
        raise store.WorkspaceIntegrityError("retained migration delta: " + message)


def _immutable_source(connection):
    return _is_read_only_workspace_snapshot(connection) and bool(
        getattr(connection, "_workspace_immutable_snapshot", False))


def _hash(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


class _SourceProgress:
    """Cooperative source observation, not a wall-time or completion claim.

    The callback must not query this source connection. SQLite swallows Python
    progress-handler exceptions, so retain their identity and re-raise outside
    SQLite rather than turning arbitrary observer errors into requested stops.
    """
    def __init__(self, callback, cut):
        self.callback, self.cut = callback, cut
        self.phase, self.work = "schema", {}
        self.last_report = float("-inf")
        self.sql_exception = None

    def poll(self, *, force=False):
        if self.callback is None:
            return
        now = time.monotonic()
        if force or now - self.last_report >= 0.25:
            self.last_report = now
            self.callback({"point": "source_derivation", "phase": self.phase,
                           "cut": self.cut, "work": dict(self.work)})

    def enter(self, phase):
        self.phase = phase
        self.poll(force=True)

    def sqlite(self):
        if self.sql_exception is not None:
            return 1
        try:
            self.poll()
        except BaseException as error:
            self.sql_exception = error
            return 1
        return 0


class _Budget:
    def __init__(self, limits, progress=None):
        if (not isinstance(limits, Mapping) or set(limits) != LIMIT_KEYS
                or any(type(value) is not int or value < 1 for value in limits.values())):
            raise ValueError("delta limits must contain every closed positive work dimension")
        self.limits = dict(limits)
        self.work = dict.fromkeys(sorted(LIMIT_KEYS), 0)
        self.work.update(source_records=0, capture_fanout=0)
        self.envelopes = {}
        self.progress = progress
        if progress is not None:
            progress.work = self.work

    def poll(self):
        if self.progress is not None:
            self.progress.poll()

    def phase(self, name):
        if self.progress is not None:
            self.progress.enter(name)

    def add(self, name, amount=1):
        _require(type(amount) is int and amount >= 0, "negative/invalid work accounting")
        self.work[name] += amount
        if name in self.limits and self.work[name] > self.limits[name]:
            raise DeltaAdmissionError(f"source cut exceeds qualified {name} limit "
                                      f"({self.work[name]} > {self.limits[name]})")
        self.poll()


def _sized_row(connection, table, columns, primary, budget, seen):
    """Inspect bytes before materializing one exactly keyed persisted row."""
    key = (table, tuple(primary.items()))
    where = " AND ".join(f'"{name}"=?' for name in primary)
    if key not in seen:
        sizes = "+".join(f'coalesce(length(CAST("{name}" AS BLOB)),0)' for name in columns)
        row = connection.execute(f'SELECT {sizes} FROM "{table}" WHERE {where}',
                                 tuple(primary.values())).fetchone()
        _require(row is not None, "journal/source named row is absent")
        budget.add("source_bytes", row[0])
        seen.add(key)
    row = connection.execute(f'SELECT * FROM "{table}" WHERE {where}',
                             tuple(primary.values())).fetchone()
    _require(row is not None, "source row disappeared")
    return row


def _envelope(connection, project_id, cut, budget):
    if cut in budget.envelopes:
        return budget.envelopes[cut]
    columns = ("changed_heads_json", "changed_head_rows_json", "auxiliary_writes_json",
               "evidence_head_advances_json", "authorization_json", "owner_content_index_json")
    sizes = "+".join(f'coalesce(length(CAST("{name}" AS BLOB)),0)' for name in columns)
    row = connection.execute(f"SELECT {sizes} FROM transition_journal WHERE project_commit_no=?",
                             (cut,)).fetchone()
    _require(row is not None, "source cut journal is absent")
    budget.add("journal_bytes", row[0])
    result_bytes = connection.execute("SELECT coalesce(length(CAST(result_json AS BLOB)),0) "
        "FROM command_result WHERE project_commit_no=? LIMIT 2", (cut,)).fetchall()
    _require(len(result_bytes) == 1, "source cut result is absent or duplicated")
    budget.add("journal_bytes", result_bytes[0][0])
    result = store._validated_commit_envelope(connection, project_id=project_id, commit_no=cut,
                                             _allow_sealed_delete=True)
    _require(result is not None, "source owner lacks its exact envelope")
    budget.add("journal_items", len(result.changed_heads) + len(result.auxiliary_writes)
               + len(result.evidence_head_advances))
    budget.envelopes[cut] = result
    return result


def _journal(connection, project_id, cut, budget):
    result = _envelope(connection, project_id, cut, budget)
    _require(result is not None and result.changed_head_rows_by_reference is not None,
             "tail cut lacks exact root6 row commitments")
    return result


def _capture_candidates(connection, journal, prepared, add_capture, authenticate_evidence):
    """Enumerate only changed coverage and exact checkpoint/terminal boundaries.

    Keyset scans deliberately replace the ordinary writer's aggregate sets.
    Scope relations are named by exact Evidence revisions, never endpoint heads.
    """
    cut = int(journal.row["project_commit_no"])

    def epoch_captures(mission, epoch, *, output_only=False):
        after = ("", "")
        while True:
            rows = connection.execute("SELECT c.created_at,c.capture_id FROM raw_capture AS c "
                "INDEXED BY raw_capture_mission_epoch_order "
                "WHERE c.mission_id=? AND c.executive_epoch_id=? AND (c.created_at,c.capture_id)>(?,?) "
                + ("AND c.capture_kind='output' " if output_only else "")
                + "AND EXISTS(SELECT 1 FROM transition_journal AS j WHERE j.command_kind='commit_raw_capture' "
                "AND json_extract(j.auxiliary_writes_json,'$[#-1].primary_key.capture_id')=c.capture_id "
                "AND j.project_commit_no<=?) ORDER BY c.created_at,c.capture_id LIMIT 256",
                (mission, epoch, *after, cut)).fetchall()
            if not rows:
                return
            for row in rows:
                add_capture(str(row["capture_id"]))
                after = (str(row["created_at"]), str(row["capture_id"]))

    def scope_rows(evidence_id, revision):
        if revision is None:
            return
        authenticate_evidence(evidence_id, revision)
        after = -1
        while True:
            rows = connection.execute("SELECT source_ordinal,capture_id FROM evidence_capture_source "
                "WHERE evidence_id=? AND evidence_revision=? AND source_ordinal>? ORDER BY source_ordinal LIMIT 256",
                (evidence_id, revision, after)).fetchall()
            if not rows:
                return
            for row in rows:
                add_capture(str(row["capture_id"]))
                after = row["source_ordinal"]

    for advance in journal.evidence_head_advances:
        scope_rows(str(advance["evidence_id"]), advance["expected_revision"])
        scope_rows(str(advance["evidence_id"]), advance["target_revision"])
    for item in prepared:
        row, name = item.values, item.table.value
        if name in {"raw_capture", "raw_capture_artifact", "evidence_capture_source",
                    "capture_scope_annotation_revision"}:
            add_capture(str(row["capture_id"]))
        if name == "capture_scope_annotation_revision" and row["predecessor_revision"] is not None:
            old = connection.execute("SELECT capture_id FROM capture_scope_annotation_revision "
                "WHERE annotation_id=? AND revision=?", (row["annotation_id"], row["predecessor_revision"])).fetchone()
            _require(old is not None, "annotation predecessor missing")
            add_capture(str(old[0]))
        if name == "executive_epoch_event" and row["event_kind"] in {"checkpointed", "failed_before_checkpoint"}:
            epoch_captures(row["mission_id"], row["executive_epoch_id"])
        if name == "continuation_checkpoint":
            cut = int(journal.row["project_commit_no"])
            old = capture._checkpoint_at_cut(connection, str(journal.row["project_id"]),
                                             str(row["mission_id"]), cut - 1)
            lower = -1 if old is None else int(old["project_commit_no"])
            after = lower
            while True:
                rows = connection.execute("SELECT j.project_commit_no, "
                    "json_extract(j.auxiliary_writes_json,'$[#-1].primary_key.capture_id') AS capture_id "
                    "FROM transition_journal AS j INDEXED BY transition_journal_capture_commit "
                    "JOIN raw_capture c ON c.capture_id=json_extract(j.auxiliary_writes_json,'$[#-1].primary_key.capture_id') "
                    "WHERE j.command_kind='commit_raw_capture' AND j.project_commit_no>? "
                    "AND j.project_commit_no<=? AND c.mission_id=? ORDER BY j.project_commit_no LIMIT 256",
                    (after, cut, row["mission_id"])).fetchall()
                if not rows:
                    break
                for value in rows:
                    add_capture(str(value["capture_id"]))
                    after = value["project_commit_no"]
            # Failed old output changes when its terminal crosses the baseline.
            after = lower
            while True:
                terminals = connection.execute("SELECT project_commit_no,executive_epoch_id FROM executive_epoch_event "
                    "WHERE mission_id=? AND project_commit_no>? AND project_commit_no<=? "
                    "AND event_kind='failed_before_checkpoint' ORDER BY project_commit_no LIMIT 256",
                    (row["mission_id"], after, cut)).fetchall()
                if not terminals:
                    break
                for terminal in terminals:
                    epoch_captures(row["mission_id"], terminal["executive_epoch_id"], output_only=True)
                    after = terminal["project_commit_no"]


def _derive_inner(connection, *, project_id, cut, limits, schema_version, cache=None, progress=None):
    _require(_immutable_source(connection), "source is not an immutable read-only workspace snapshot")
    _require(type(cut) is int and cut > 0, "cut must be a positive integer")
    metadata = connection.execute("SELECT project_id,current_project_commit,schema_version,root_digest_version "
                                  "FROM workspace_metadata WHERE singleton=1").fetchone()
    _require(metadata is not None and metadata["project_id"] == project_id
        and (metadata["schema_version"], metadata["root_digest_version"]) == (schema_version, 6)
        and cut <= metadata["current_project_commit"], "source endpoint/profile differs")
    budget, seen_rows = _Budget(limits, progress), set()
    _require(cache is None or isinstance(cache, SourceCache) and cache.source is connection,
             "projection cache belongs to another source connection")
    budget.phase("journal_authentication")
    journal = _journal(connection, project_id, cut, budget)
    candidates, created, prepared, base_cache, result_cache = {}, set(), [], {}, {}
    capture_ids, new_captures = set(), set()
    evidence_authenticated, capture_origins = {}, {}
    index = None

    def get_index():
        nonlocal index
        if index is None:
            binding = store._owner_content_binding_at_cut(connection, project_id=project_id,
                                                         source_project_commit=cut)
            index = access._index(connection, binding["owner_content_index"])
        return index

    def size_related(table, primary):
        spec = store._ROOT6_AUXILIARY_SPECS[store.AuxiliaryTable(table)]
        where = " AND ".join(f'"{name}"=?' for name in primary)
        rows = connection.execute(f'SELECT {",".join(spec.primary_key)} FROM "{table}" WHERE {where} LIMIT ?',
            (*primary.values(), limits["journal_items"] + 1)).fetchall()
        budget.add("journal_items", len(rows))
        for row in rows:
            _sized_row(connection, table, spec.columns, dict(zip(spec.primary_key, row)), budget, seen_rows)

    def authenticate_evidence(identity, revision, origin=None):
        key = (identity, revision)
        if key not in evidence_authenticated:
            row = size_source("evidence", identity, revision)
            size_related("evidence_blob", {"evidence_id": identity, "evidence_revision": revision})
            size_related("evidence_capture_source", {"evidence_id": identity, "evidence_revision": revision})
            if origin is None and row["project_commit_no"] is not None:
                origin = row["project_commit_no"]
            if origin is None:
                # A root6 snapshot may retain an Evidence row created before
                # the native-origin column existed. Use its authenticated
                # retained posting, never a full journal-origin scan.
                document = store._validated_evidence_payload_from_row(connection, row)
                mission = access._mission_id(document, "evidence")
                posting = get_index().posting(inventory_directory_key(project_id, mission,
                    "retained_history", "root", "evidence"), ("evidence", identity, revision))
                _require(posting is not None and posting.payload_digest == row["payload_digest"],
                         "Evidence lacks exact retained origin")
                origin = posting.origin_commit
            origin_journal = _envelope(connection, project_id, origin, budget)
            specs = (store._ROOT6_AUXILIARY_SPECS if row["project_commit_no"] is not None
                else store._auxiliary_specs_for_exact_journal(connection, project_id=project_id,
                    journal=origin_journal, current_root_digest_version=6,
                    current_specs=store._ROOT6_AUXILIARY_SPECS))
            document = store._validated_evidence_payload_from_row(connection, row,
                journal=origin_journal, auxiliary_specs=specs)
            store._require_evidence_source_references(connection, row, origin_journal, auxiliary_specs=specs)
            evidence_authenticated[key] = (origin, document, row)
        value = evidence_authenticated[key]
        _require(origin is None or origin == value[0], "Evidence source origin changed")
        return value

    def affected(kind, identity, mission):
        key = (kind, identity)
        if key not in candidates:
            budget.add("affected_owners")
            candidates[key] = mission
        _require(candidates[key] == mission, "one owner changed Mission scope")

    def size_source(kind, identity, revision):
        if kind == "evidence":
            table, columns, primary = "evidence_item_revision", store._ROOT6_AUXILIARY_SPECS[store.AuxiliaryTable.EVIDENCE_ITEM_REVISION].columns, {"evidence_id": identity, "revision": revision}
        elif kind == "capture-annotation":
            table, columns, primary = "capture_scope_annotation_revision", store._ROOT6_AUXILIARY_SPECS[store.AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION].columns, {"annotation_id": identity, "revision": revision}
        else:
            object_id = store.TypedWorkspaceId(store.IdentityKind(kind), identity)
            table, _ = store._REVISION_TABLES[object_id.kind]
            columns, primary = store._REVISION_DIGEST_COLUMNS, {"object_id": identity, "revision": revision}
        return _sized_row(connection, table, columns, primary, budget, seen_rows)

    def base(kind, identity, revision, digest, origin=None):
        key = (kind, identity, revision, digest)
        if key not in base_cache:
            source_row = size_source(kind, identity, revision)
            if kind == "evidence":
                origin, document, row = authenticate_evidence(identity, revision, origin)
            elif kind != "capture-annotation" and origin is not None:
                object_id = store.TypedWorkspaceId(store.IdentityKind(kind), identity)
                origin_journal = _envelope(connection, project_id, origin, budget)
                store._validate_typed_revision_row(object_id, source_row)
                store._require_typed_revision_binding(origin_journal, object_id, source_row)
            value = None if cache is None else cache.get(key)
            if value is None:
                budget.poll()
                if kind == "evidence":
                    _require(row["payload_digest"] == digest, "Evidence payload differs from selected source")
                    value = access.owner_source_projection(project_id=project_id, kind=kind,
                        identity=identity, revision=revision, payload_digest=digest,
                        origin_commit=origin, document=document, row=row)
                else:
                    value = access.read_authenticated_source(connection, project_id=project_id,
                        reference={"kind": kind, "identity": identity, "revision": revision, "payload_sha256": digest},
                        indexed_origin_commit=origin)
                if cache is not None:
                    cache.put(key, value, poll=budget.poll)
                budget.poll()
            base_cache[key] = value
        value = base_cache[key]
        _require(origin is None or value.origin_commit == origin, "source origin differs")
        return value

    budget.phase("changed_source_projection")
    for raw in journal.changed_heads:
        budget.poll()
        reference = store._parse_journal_revision_reference(raw)
        kind, identity, revision = reference.object_id.kind.value, reference.object_id.value, reference.revision
        row = size_source(kind, identity, revision)
        store._validate_typed_revision_row(reference.object_id, row)
        store._require_typed_revision_binding(journal, reference.object_id, row)
        if kind in access.PROJECTION_FIELDS["root"]:
            value = base(kind, identity, revision, str(row["payload_digest"]), cut)
            affected(kind, identity, value.mission_id)
            created.add((kind, identity, revision))

    for ref in journal.auxiliary_writes:
        budget.poll()
        name = str(ref["table"])
        if name not in _RELEVANT:
            continue
        table = store.AuxiliaryTable(name)
        spec = store._ROOT6_AUXILIARY_SPECS[table]
        _require(set(ref["primary_key"]) == set(spec.primary_key), "auxiliary primary key differs")
        row = _sized_row(connection, name, spec.columns, dict(ref["primary_key"]), budget, seen_rows)
        values = {column: row[column] for column in spec.columns}
        _require(store._row_digest(name, values) == ref["row_digest"], "auxiliary row differs from its journal")
        prepared.append(store._PreparedAuxiliary(table, values, str(ref["row_digest"])))
        if name == "raw_capture":
            new_captures.add(str(row["capture_id"]))
        if name in {"evidence_item_revision", "capture_scope_annotation_revision"}:
            kind = "evidence" if name == "evidence_item_revision" else "capture-annotation"
            identity = str(row["evidence_id"] if kind == "evidence" else row["annotation_id"])
            try:
                value = base(kind, identity, row["revision"], str(row["payload_digest"]), cut)
            except access._NotSearchableSource:
                continue
            affected(kind, identity, value.mission_id)
            created.add((kind, identity, row["revision"]))
    for advance in journal.evidence_head_advances:
        budget.poll()
        identity, revision = str(advance["evidence_id"]), advance["target_revision"]
        try:
            value = base("evidence", identity, revision, str(advance["target_payload_digest"]))
        except access._NotSearchableSource:
            continue
        affected("evidence", identity, value.mission_id)
    for retired in json.loads(journal.row["authorization_json"]).get("retired_heads", ()):
        budget.poll()
        kind, identity, revision = str(retired["kind"]), str(retired["object_id"]), retired["revision"]
        if kind in access.PROJECTION_FIELDS["root"] and kind != "capture":
            row = size_source(kind, identity, revision)
            value = base(kind, identity, revision, str(row["payload_digest"]))
            affected(kind, identity, value.mission_id)

    def add_capture(identity):
        budget.poll()
        if identity not in capture_origins:
            budget.add("affected_owners")
            budget.add("capture_fanout")
            spec = store._ROOT6_AUXILIARY_SPECS[store.AuxiliaryTable.RAW_CAPTURE]
            _sized_row(connection, "raw_capture", spec.columns, {"capture_id": identity}, budget, seen_rows)
            origins = connection.execute("SELECT project_commit_no FROM transition_journal "
                "WHERE command_kind='commit_raw_capture' "
                "AND json_extract(auxiliary_writes_json,'$[#-1].primary_key.capture_id')=? LIMIT 2",
                (identity,)).fetchall()
            _require(len(origins) == 1, "Capture lacks one exact source envelope")
            _envelope(connection, project_id, origins[0][0], budget)
            origin = store._validated_raw_capture_origin_row_from_connection(connection,
                project_id=project_id, capture_id=identity)
            _require(origin is not None, "affected Capture lacks authenticated origin")
            capture_origins[identity] = origin[1]
            # A fixed endpoint can contain late captures for an earlier epoch.
            # They did not exist at this source cut and are not its delta.
            if origin[1] <= cut:
                capture_ids.add(identity)
    budget.phase("capture_candidates")
    _capture_candidates(connection, journal, prepared, add_capture, authenticate_evidence)

    actions = {name: {} for name in _ACTIONS}
    fingerprints = {}
    def fingerprint(source):
        key = id(source)
        if key not in fingerprints:
            fields = []
            for variant, values in sorted(source.fields.items()):
                for field, text in sorted(values.items()):
                    digest, size = hashlib.sha256(), 0
                    for start in range(0, len(text), 16384):
                        raw = text[start:start + 16384].encode("utf-8")
                        budget.add("projection_bytes", len(raw))
                        size += len(raw)
                        digest.update(raw)
                    budget.add("source_fields")
                    fields.append([variant, field, size, digest.hexdigest()])
            budget.add("source_records")
            from .native_store import _native_header
            fingerprints[key] = _hash({"header": _native_header(source), "fields": fields})
        return fingerprints[key]

    def add(action, source):
        digest = fingerprint(source)
        if digest not in actions[action]:
            budget.add("scope_actions")
            actions[action][digest] = source

    def historical(kind, identity, mission, posting, selected_cut):
        if posting is None:
            return None
        _require(tuple(posting.key[:2]) == (kind, identity) and posting.origin_commit <= selected_cut,
                 "retained occurrence escaped selected source cut")
        reference = dict(posting.metadata.get("reference", {}))
        _require(reference == {"kind": kind, "identity": identity, "revision": posting.key[2],
            "payload_sha256": posting.payload_digest}, "retained reference differs")
        selected = posting.metadata.get("selected_at_commit")
        retired = posting.metadata.get("retired_at_commit")
        _require(all(value is None or type(value) is int and value >= posting.origin_commit
                     for value in (selected, retired)), "retained selection/retirement differs")
        selected = selected if selected is not None and selected <= selected_cut else None
        retired = retired if retired is not None and retired <= selected_cut else None
        key = (kind, identity, posting.key[2], selected, retired)
        if key not in result_cache:
            value = base(kind, identity, posting.key[2], posting.payload_digest, posting.origin_commit)
            _require(value.mission_id == mission and value.handle == posting.reference,
                     "indexed source scope/handle differs")
            result_cache[key] = replace(value, selected_at_commit=selected, retired_at_commit=retired)
        return result_cache[key]

    budget.phase("historical_selection")
    if candidates or capture_ids:
        index = get_index()
    with index.operation() if index is not None else nullcontext():
        for (kind, identity), mission in sorted(candidates.items()):
            budget.poll()
            directory = inventory_directory_key(project_id, mission, "retained_history", "root", kind)
            old_post = access.current_inventory_posting_at_cut(index, project_id=project_id,
                mission_id=mission, kind=kind, identity=identity, cut=cut - 1)
            new_post = access.current_inventory_posting_at_cut(index, project_id=project_id,
                mission_id=mission, kind=kind, identity=identity, cut=cut)
            before = historical(kind, identity, mission, old_post, cut - 1)
            after = historical(kind, identity, mission, new_post, cut)
            if (None if before is None else fingerprint(before)) != (None if after is None else fingerprint(after)):
                if before is not None:
                    add("removed_current", before)
                if after is not None:
                    add("added_current", after)
            revisions = {revision for k, i, revision in created if (k, i) == (kind, identity)}
            revisions.update(value.revision for value in (before, after) if value is not None)
            for revision in sorted(revisions):
                posting = index.posting(directory, (kind, identity, revision))
                _require(posting is not None, "journaled source absent from retained inventory")
                new = historical(kind, identity, mission, posting, cut)
                old = None if posting.origin_commit == cut else historical(kind, identity, mission, posting, cut - 1)
                if old is None or fingerprint(old) != fingerprint(new):
                    if old is not None:
                        add("removed_retained", old)
                    add("added_retained", new)

        for identity in sorted(capture_ids):
            budget.poll()
            spec = store._ROOT6_AUXILIARY_SPECS[store.AuxiliaryTable.RAW_CAPTURE]
            _sized_row(connection, "raw_capture", spec.columns, {"capture_id": identity}, budget, seen_rows)
            # Bound metadata artifacts before custody helper materializes them.
            size_related("raw_capture_artifact", {"capture_id": identity})
            custody, origin = capture._capture(connection, project_id, identity)
            _require(origin <= cut, "affected Capture is newer than the cut")
            mission = str(custody["mission_id"])
            values = []
            for selected_cut in (cut - 1, cut):
                posting = access.current_inventory_posting_at_cut(index, project_id=project_id,
                    mission_id=mission, kind="capture", identity=identity, cut=selected_cut)
                if posting is None:
                    _require(origin > selected_cut, "existing Capture has no root projection")
                    values.append(None)
                    continue
                descriptor, occurrence = capture.capture_projection_at_cut(connection,
                    project_id=project_id, capture=custody, source_project_commit=selected_cut,
                    occurrence_origin_commit=posting.origin_commit)
                _require(dict(posting.metadata.get("capture_descriptor", {})) == descriptor
                    and posting.key[2] == occurrence and posting.source_origin_commit == origin,
                    "Capture occurrence differs from exact-cut source owners")
                key = ("capture-root", identity, occurrence)
                if key not in result_cache:
                    result_cache[key] = capture._root_source(project_id, custody, origin, descriptor, occurrence)
                value = result_cache[key]
                _require(value.payload_digest == posting.payload_digest and value.handle == posting.reference,
                         "Capture occurrence custody digest differs")
                _require(dict(posting.metadata.get("reference", {})) == value.reference,
                         "Capture occurrence reference differs")
                values.append(value)
            before, after = values
            if before is None or fingerprint(before) != fingerprint(after):
                if before is not None:
                    add("removed_current", before)
                add("added_current", after)
                add("added_retained", after)
            if identity in new_captures:
                _require(origin == cut, "new Capture origin differs from source journal")
                for value in access.capture_source_projections(project_id=project_id, capture=custody, origin_commit=origin):
                    directory = inventory_directory_key(project_id, mission, "retained_history", "delegated", value.kind)
                    posting = index.posting(directory, (value.kind, value.identity, value.revision))
                    _require(posting is not None and posting.payload_digest == value.payload_digest
                        and posting.origin_commit == origin and posting.reference == value.handle,
                        "new delegated Capture source lacks exact indexed custody")
                    add("added_current", value)
                    add("added_retained", value)

    delta = access.OwnerContentDelta(**{name: tuple(values.values()) for name, values in actions.items()})
    commit = connection.execute("SELECT root_digest FROM project_commit WHERE commit_no=?", (cut,)).fetchone()
    previous = connection.execute("SELECT root_digest,transition_head_digest FROM project_commit WHERE commit_no=?", (cut - 1,)).fetchone()
    _require(commit is not None and previous is not None, "source cut endpoints missing")
    summary = {"contract": CONTRACT, "project_id": project_id, "cut": cut,
        "source_cut": metadata["current_project_commit"], "root_digest": commit[0],
        "previous_root_digest": previous[0], "previous_journal_digest": previous[1],
        "journal_digest": journal.row["digest_sha256"], "work": budget.work,
        "delta_sha256": _hash({name: sorted(values) for name, values in actions.items()})}
    budget.phase("source_delta_ready")
    return summary, delta


def _derive(connection, *, schema_version=12, **arguments):
    # Reuse the Store's existing exact-envelope cache only within this bounded
    # immutable cut derivation. Capture custody/coverage helpers frequently
    # refer to the same original or terminal envelope; no history scan/cache is
    # introduced and no scientific selection authority comes from this cache.
    _require(_immutable_source(connection), "source is not an immutable read-only workspace snapshot")
    cache, project_id = arguments.get("cache"), arguments["project_id"]
    _require(cache is None or isinstance(cache, SourceCache) and cache.source is connection,
             "projection cache belongs to another source connection")
    callback = arguments.pop("progress", None)
    progress = _SourceProgress(callback, arguments["cut"])
    # This owner exclusively borrows the immutable connection's progress slot
    # for this call. The catch-up caller scopes other source handlers outside
    # it; SQLite has no public API for retrieving an existing handler.
    if callback is not None:
        connection.set_progress_handler(progress.sqlite, 4096)
    owns_snapshot = False
    try:
        progress.poll(force=True)
        # Nested exact Store readers reuse the sealed schema proof only in a
        # held read snapshot. An immutable URI alone does not enter SQLite's
        # transaction state. Borrow a caller snapshot or open our own, without
        # weakening the live Store's WAL requirement or changing the database.
        if not connection.in_transaction:
            connection.execute("BEGIN")
            owns_snapshot = True
        verified = None if cache is None else cache.schema
        if verified is None:
            verified = store.verify_schema_contract(connection, schema_version=schema_version, allow_sealed_delete=True)
            if cache is not None:
                cache.schema = verified
        schema_token = store._ACTIVE_SEALED_READ_SCHEMA.set((connection, project_id, verified))
        token = store._ACTIVE_COMMIT_ENVELOPE_CACHE.set((connection, {}))
        try:
            return _derive_inner(connection, schema_version=schema_version, progress=progress, **arguments)
        finally:
            store._ACTIVE_COMMIT_ENVELOPE_CACHE.reset(token)
            store._ACTIVE_SEALED_READ_SCHEMA.reset(schema_token)
    except BaseException:
        if progress.sql_exception is not None:
            raise progress.sql_exception
        raise
    finally:
        if callback is not None:
            connection.set_progress_handler(None, 0)
        if owns_snapshot and connection.in_transaction:
            connection.execute("ROLLBACK")


def prepare_cut(source, *, project_id, cut, limits, cache=None, progress=None):
    """Derive scalar evidence and its native delta in one authenticated pass.

    The caller compares the scalar evidence with its admitted source-chain
    plan before applying the returned delta. Optional progress supplies stop
    checks during Python loops and source SQL, without claiming an indivisible
    owner callback's wall-time bound. It must not query the source connection.
    """
    return _derive(source, project_id=project_id, cut=cut, limits=limits,
                   cache=cache, progress=progress)


def prepare_schema13_cut(source, *, project_id, cut, limits, cache=None, progress=None):
    """Derive one original direct schema-13 transition for an enrolled native shadow."""
    from . import native_store_profile
    _require(not native_store_profile.has_profile(source), "schema13 catch-up requires the original Python serving graph")
    return _derive(source, schema_version=13, project_id=project_id, cut=cut,
                   limits=limits, cache=cache, progress=progress)


def inspect_cut(source, *, project_id, cut, limits, cache=None, progress=None):
    """Return bounded scalar admission evidence; retain no projected bodies."""
    return prepare_cut(source, project_id=project_id, cut=cut, limits=limits,
                       cache=cache, progress=progress)[0]


def derive_delta(source, *, plan, limits, cache=None, progress=None):
    """Re-derive the admitted immutable cut and reject changed source/work."""
    summary, delta = prepare_cut(source, project_id=plan["project_id"], cut=plan["cut"],
                                limits=limits, cache=cache, progress=progress)
    _require(summary == plan, "admitted cut plan changed")
    return delta


def apply_cut(target, *, previous_descriptor, delta, project_id, previous_cut, target_cut, progress=None):
    """Stage/finalize one cut; the caller alone commits its durable cursor.

    A stop or exception requires outer rollback then rhx_abort. Native finalize
    success is pre-COMMIT, not a durable catch-up result. Large native callbacks
    retain the measured whole-cut interruption/replay bound.
    """
    from . import native_store as native
    _require(target.in_transaction and type(previous_cut) is int and target_cut == previous_cut + 1,
             "apply requires the caller's exact next-cut transaction")
    bridge = native.bridge_for(target)
    def call(previous, control, chunk=b""):
        if progress is not None:
            progress({"point": "before_native_control", "action": control["action"]})
        result = bridge.save_content(previous, control, chunk)
        if progress is not None:
            progress({"point": "after_native_control", "action": control["action"],
                "phase": result.get("phase"), "apply_phase": result.get("apply_phase"),
                "processed": result.get("processed")})
        return result
    descriptor = native._apply_delta_stream(call, previous_descriptor, delta,
        store_cut={"project_id": project_id, "previous": previous_cut, "target": target_cut})
    if progress is not None:
        progress({"point": "before_native_finalize", "cut": target_cut})
    bridge.call("rhx_finalize", previous_descriptor, descriptor)
    if progress is not None:
        progress({"point": "native_finalized_before_outer_commit", "cut": target_cut})
    return descriptor
