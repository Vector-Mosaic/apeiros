"""Closed test-only adapter for the staging-built experimental Rust extension.

This is not a production factory or a scientific Store implementation. The full
Store fixture owns truthful schema/descriptor introduction, semantic handlers,
fences, source authentication and commit. In particular historical-current
queries are not replaced with retained-history filtering to hide a missing
temporal access path.
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import stat
import unicodedata

from research_core.owner_content_index import Posting
from research_core.research_model import deep_thaw

PACKAGE = Path(__file__).parent / "native_index_engine_prototype"
EXPERIMENTAL_DDL = json.loads((PACKAGE / "schema.json").read_text(encoding="utf-8"))
MAIN_DDL = tuple(EXPERIMENTAL_DDL["main"])
TEMP_DDL = tuple(EXPERIMENTAL_DDL["temp"])
_IMPORT_JSON_BYTES = 64 * 1024 * 1024
_IMPORT_SOURCE_COUNT = 32
EXPERIMENTAL_LIMITS = (
    "Experimental native current/retained/temporal index; not a production index or full Store qualification.",
    "Historical-current reads require an explicitly introduced temporal manifest; non-temporal control imports cannot silently use retained filtering.",
    "Same-connection SQLite extension lifetime is implemented; no persistent service, pool or cross-connection cache is claimed.",
    "Request/source block bound is 64 MiB, page key bound 2048 bytes, page value bound 1000000 bytes; these are experiment limits, not scientific admission changes.",
    "TEMP overlay may spill under SQLite settings; envelope/page/cache sizes are not a process-RSS bound.",
    "Logical-key/prefix compression, compact IDs, complete audit, crash recovery and temporal indexing remain unqualified.",
    "Qualification graph audit has explicit one-million-page and one-million-block map envelopes; it is not a per-save check or a process-RSS bound.",
)


def validate_descriptor(descriptor, *, projection_profile_digest):
    """Pure journal shape/profile check; root/source authority stays with Store."""
    if (not isinstance(descriptor, dict)
            or set(descriptor) != {"contract_version", "prototype", "projection_profile_digest", "generation", "root_digest"}
            or type(descriptor["contract_version"]) is not int or descriptor["contract_version"] != 1
            or descriptor["prototype"] != "rhx-index-v1"
            or descriptor["projection_profile_digest"] != projection_profile_digest
            or not isinstance(projection_profile_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", projection_profile_digest) is None
            or type(descriptor["generation"]) is not int or not 1 <= descriptor["generation"] < 2**64
            or not isinstance(descriptor["root_digest"], str)
            or re.fullmatch(r"[0-9a-f]{64}", descriptor["root_digest"]) is None):
        raise ValueError("native descriptor shape/profile differs")
    return descriptor


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _scientific_cut(value):
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError("native temporal cut must be a nonnegative Store integer")
    return value


def _cut_envelope(value, *, previous_name, target_name):
    if (not isinstance(value, dict)
            or set(value) != {"project_id", previous_name, target_name}
            or not isinstance(value["project_id"], str) or not value["project_id"]):
        raise ValueError("native temporal cut envelope differs")
    previous = _scientific_cut(value[previous_name])
    target = _scientific_cut(value[target_name])
    if target != previous + 1:
        raise ValueError("native temporal target must be the next actual Store cut")
    return dict(value)


@lru_cache(maxsize=1)
def casefold_configuration():
    """Exact runtime Python table, not Unicode lowercase or a guessed version.

    Configuration cost belongs in any complete startup/save experiment. The
    mapping is shared only within this Python process; native configuration and
    the experimental profile digest bind its exact bytes on each connection.
    """
    mappings = []
    for scalar in range(0x110000):
        if 0xD800 <= scalar <= 0xDFFF:
            continue
        character = chr(scalar)
        folded = character.casefold()
        if folded != character:
            mappings.append([scalar, folded])
    return {"unicode_version": unicodedata.unidata_version, "mappings": mappings}


def _admitted_library():
    descriptor_path = os.environ.get("RH_INDEX_PROTOTYPE_DESCRIPTOR")
    if not descriptor_path:
        raise RuntimeError("fixed staging Rust build descriptor is required; no local compiler fallback")
    path = Path(descriptor_path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("prototype build descriptor is not an absolute ordinary file")
    if path.stat().st_size > 16384:
        raise ValueError("prototype build descriptor is oversized")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if (receipt.get("schema") != "wc.rh_staging_rust_index_build.v1"
            or receipt.get("toolchain") != "1.95.0"
            or receipt.get("target") != "x86_64-unknown-linux-gnu"
            or receipt.get("profile") != "release"):
        raise ValueError("prototype build receipt identity differs")
    library = Path(receipt["library_path"])
    if (not library.is_absolute() or library.is_symlink() or not library.is_file()
            or library.name != "librh_index_engine_prototype.so"):
        raise ValueError("prototype library is not the exact admitted artifact")
    details = library.stat()
    if (not stat.S_ISREG(details.st_mode) or details.st_nlink != 1
            or details.st_mode & 0o222 or details.st_size != receipt["library_bytes"]):
        raise ValueError("prototype library is not sealed read-only")
    if hashlib.sha256(library.read_bytes()).hexdigest() != receipt["library_sha256"]:
        raise ValueError("prototype library digest differs")
    package = Path(__file__).parent / "native_index_engine_prototype"
    for filename, field in (("Cargo.toml", "manifest_sha256"), ("Cargo.lock", "lock_sha256")):
        if hashlib.sha256((package / filename).read_bytes()).hexdigest() != receipt[field]:
            raise ValueError("prototype library manifest/lock differs from selected test source")
    entries = []
    for source in sorted(package.rglob("*")):
        if source.is_symlink():
            raise ValueError("prototype source closure contains a symlink")
        if source.is_file():
            raw = source.read_bytes()
            entries.append([source.relative_to(package).as_posix(), len(raw), hashlib.sha256(raw).hexdigest()])
    encoded = json.dumps(entries, separators=(",", ":"), ensure_ascii=True).encode()
    if hashlib.sha256(encoded).hexdigest() != receipt["input_sha256"]:
        raise ValueError("prototype library source closure differs from selected tests")
    return library, receipt


def source_envelope(source):
    return {name: deep_thaw(getattr(source, name)) for name in (
        "project_id", "mission_id", "kind", "identity", "revision", "payload_digest",
        "origin_commit", "document", "fields", "source_origin_commit",
        "selected_at_commit", "retired_at_commit", "inventory_metadata",
    )}


def delta_envelope(delta):
    """Encode each repeated immutable source reference only once per operation.

    This is an operation-local transport graph, not a retained cache. A source's
    scientific payload digest is deliberately NOT its interning identity:
    current/retained qualifications and Capture projection occurrences differ.
    Equal but distinct SourceProjection objects remain separate records; native
    preparation may share work only after validating their complete meaning.
    """
    records, indices, actions = [], {}, {}
    for name in ("removed_current", "removed_retained", "added_current", "added_retained"):
        selected = []
        for source in getattr(delta, name):
            identity = id(source)
            if identity not in indices:
                indices[identity] = len(records)
                records.append(source_envelope(source))
            selected.append(indices[identity])
        actions[name] = selected
    return {"source_records": records, "scope_actions": actions,
            "pending_capture_projection": delta.pending_capture_projection}


def _posting(row):
    if row is None:
        return None
    value = row["value"]
    return Posting(tuple(row["key"]), value["reference"], value["payload_digest"],
        value["origin_commit"], tuple(value["positions"]), value["field_length"],
        value["source_origin_commit"], value["metadata"])


class RustIndexConnection:
    """One fresh connection's extension lifetime; caller closes the connection.

    Never load twice or replace functions in a running connection. This wrapper
    is intentionally not a second SQLite connection and cannot commit for Store.
    """
    def __init__(self, connection: sqlite3.Connection):
        if connection.in_transaction:
            raise ValueError("extension loading must precede the Store transaction")
        self.connection = connection
        library, self.build_receipt = _admitted_library()
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.enable_load_extension(True)
        try:
            connection.load_extension(str(library))
        finally:
            connection.enable_load_extension(False)
        configured = self._call("rhx_configure", casefold_configuration())
        if configured.get("configured") is not True or configured.get("prototype") != "rhx-index-v1":
            raise RuntimeError("native extension configuration failed")
        self.profile_digest = configured["projection_profile_digest"]

    def _call(self, name, *arguments):
        return self._call_serialized(name, *(_json(argument) for argument in arguments))

    def _call_serialized(self, name, *arguments):
        # Closed symbols only; no arbitrary SQL, function or library selector.
        arity = {"rhx_configure": 1, "rhx_import": 1, "rhx_apply_delta": 2,
            "rhx_read": 2, "rhx_finalize": 2, "rhx_abort": 0, "rhx_stats": 0,
            "rhx_temporal_guard": 1}
        if arity.get(name) != len(arguments) or any(type(argument) is not str for argument in arguments):
            raise ValueError("unknown native fixture call")
        sql = f"SELECT {name}({','.join('?' for _ in arguments)})"
        return json.loads(self.connection.execute(sql, arguments).fetchone()[0])

    def begin_import(self, *, temporal=None):
        request = {"action": "begin"}
        if temporal is not None:
            request["temporal"] = _cut_envelope(temporal,
                previous_name="source_cut", target_name="target_cut")
        return self._call("rhx_import", request)

    def import_batch(self, *, retained=(), current=()):
        return self._call("rhx_import", {"action": "append",
            "retained": [source_envelope(s) for s in retained],
            "current": [source_envelope(s) for s in current]})

    def import_source_batches(self, sources, *, scope):
        """Stream one authenticated unique introduction lane in fixed envelopes.

        Measure the exact UTF-8 JSON submitted, including qualification fields,
        wrappers and escaping, while encoding each source only once. This does
        not split a source, change mixed-lane import_batch semantics, or divide
        a scientific save. The caller owns the encompassing atomic transaction.
        Native source/field block limits still apply independently.
        """
        if scope == "retained":
            prefix, suffix = '{"action":"append","retained":[', '],"current":[]}'
        elif scope == "current":
            prefix, suffix = '{"action":"append","retained":[],"current":[', ']}'
        else:
            raise ValueError("native introduction source scope differs")
        overhead = len(prefix) + len(suffix)  # Fixed ASCII envelope.
        parts, size = [], overhead
        for source in sources:
            encoded = _json(source_envelope(source))
            source_bytes = len(encoded.encode("utf-8"))
            if overhead + source_bytes > _IMPORT_JSON_BYTES:
                raise ValueError("native introduction single source exceeds experimental request limit")
            if parts and (len(parts) == _IMPORT_SOURCE_COUNT
                    or size + 1 + source_bytes > _IMPORT_JSON_BYTES):
                yield self._call_serialized("rhx_import", prefix + ",".join(parts) + suffix), len(parts)
                parts, size = [], overhead
            size += source_bytes + int(bool(parts))
            parts.append(encoded)
        if parts:
            yield self._call_serialized("rhx_import", prefix + ",".join(parts) + suffix), len(parts)

    def import_temporal_events(self, events):
        """Receive bounded, independently source-authenticated selection events.

        This transport does not infer a selection timeline from retained source
        revisions. Native validation owns ordering, exact occurrence resolution
        and the introduced source horizon; Store owns the timeline's authority.
        """
        if not isinstance(events, (list, tuple)) or len(events) > 4096:
            raise ValueError("native temporal event batch must contain at most 4096 events")
        prepared = []
        for event in events:
            if not isinstance(event, dict) or set(event) != {"cut", "owner", "revision"}:
                raise ValueError("native temporal event shape differs")
            _scientific_cut(event["cut"])
            owner, revision = event["owner"], event["revision"]
            if (not isinstance(owner, (list, tuple)) or len(owner) != 5
                    or any(not isinstance(part, str) or not part for part in owner)
                    or owner[2] not in {"root", "delegated"}
                    or (revision is not None and (type(revision) is not int or revision < 0))):
                raise ValueError("native temporal event owner or revision differs")
            prepared.append({"cut": event["cut"], "owner": list(owner), "revision": revision})
        return self._call("rhx_import", {"action": "temporal_events", "events": prepared})

    def finish_temporal_import(self):
        return self._call("rhx_import", {"action": "temporal_finish"})

    def finalize(self, previous, successor):
        return self._call("rhx_finalize", previous, successor)

    def abort(self):
        return self._call("rhx_abort")

    def index(self, descriptor):
        return RustOwnerContentIndex(self, descriptor)

    def stats(self):
        return self._call("rhx_stats")


class RustOwnerContentIndex:
    # This is an API capability, not a claim that every imported descriptor has
    # temporal state. Each native cut operation authenticates that manifest and
    # rejects a control-only descriptor; it never scans retained candidates.
    supports_historical_current = True
    def __init__(self, bridge: RustIndexConnection, descriptor):
        self.bridge = bridge
        self.connection = bridge.connection
        self.descriptor = validate_descriptor(descriptor, projection_profile_digest=bridge.profile_digest)
        self.profile_digest = bridge.profile_digest
        self._previous = None

    @property
    def node_reads(self):
        return self.bridge.stats()["counters"].get("page_loads", 0)

    @property
    def nodes_written(self):
        return self.bridge.stats()["counters"].get("page_writes_staged", 0)

    @contextmanager
    def operation(self):
        try:
            yield
        finally:
            # Store owns rollback. Clear native pending state only after that
            # transaction ended, never while a nested predecessor read is using
            # the writer's valid staged successor.
            if self._previous is not None and not self.connection.in_transaction:
                self.bridge.abort()
                self._previous = None

    def apply_delta(self, delta, *, update_lifetime=True, store_cut=None):
        envelope = delta_envelope(delta)
        if store_cut is not None:
            envelope["store_cut"] = _cut_envelope(store_cut,
                previous_name="previous", target_name="target")
        previous = self.descriptor
        self._previous = previous
        self.descriptor = self.bridge._call("rhx_apply_delta", previous, envelope)
        if update_lifetime:
            self.retire_previous_root(previous)
        return self.descriptor

    def retire_previous_root(self, previous):
        if self._previous != previous:
            raise ValueError("native late finalization requires this operation's exact predecessor")
        self.bridge.finalize(previous, self.descriptor)
        self._previous = None

    def _pages(self, request):
        while True:
            page = self.bridge._call("rhx_read", self.descriptor, request)
            for row in page["items"]:
                yield _posting(row)
            if not page["has_more"]:
                return
            if not page["items"] or page["next_after"] is None:
                raise ValueError("native continuation failed to advance")
            request = {**request, "after": page["next_after"]}

    def postings(self, directory, *, after=None, reverse=False):
        return self._pages({"op": "postings", "directory": list(directory),
            "after": None if after is None else list(after), "reverse": reverse, "limit": 128})

    def posting(self, directory, key):
        return _posting(self.bridge._call("rhx_read", self.descriptor,
            {"op": "posting", "directory": list(directory), "key": list(key)})["item"])

    def posting_at_or_before(self, directory, key):
        return _posting(self.bridge._call("rhx_read", self.descriptor,
            {"op": "posting_at_or_before", "directory": list(directory), "key": list(key)})["item"])

    def search_field(self, *, directory_prefix, query, after=None, origin_commit_at_most=None):
        if origin_commit_at_most is None:
            raise ValueError("native fixture lexical read requires its exact source cut")
        return self._pages({"op": "search_field", "directory_prefix": list(directory_prefix),
            "query": query, "after": None if after is None else list(after),
            "origin_commit_at_most": origin_commit_at_most, "limit": 128})

    def temporal_info(self):
        return self.bridge._call("rhx_read", self.descriptor, {"op": "temporal_info"})

    def inventory_at_cut(self, directory, cut, *, after=None):
        cut = _scientific_cut(cut)
        if (len(directory) != 6 or directory[0] != "owner_inventory"
                or directory[3] != "current_at_cut"):
            raise ValueError("native temporal inventory requires the current-at-cut owner directory")
        return self._pages({"op": "inventory_at_cut", "directory": list(directory),
            "cut": cut, "after": None if after is None else list(after), "limit": 128})

    def search_field_at_cut(self, *, directory_prefix, query, after=None, origin_commit_at_most=None):
        cut = _scientific_cut(origin_commit_at_most)
        if (len(directory_prefix) != 7 or directory_prefix[0] != "lexical"
                or directory_prefix[3] != "current_at_cut"):
            raise ValueError("native temporal lexical read requires the current-at-cut directory")
        return self._pages({"op": "search_field_at_cut", "directory_prefix": list(directory_prefix),
            "query": query, "after": None if after is None else list(after),
            "origin_commit_at_most": cut, "limit": 128})

    def audit_structure(self):
        return self.bridge._call("rhx_read", self.descriptor, {"op": "audit_structure"})

    def audit_temporal(self, role, *, after=None, limit=128):
        """Physical intervals/catalogues; scientific history needs its own oracle."""
        if role not in ("terms", "targets", "fragments"):
            raise ValueError("unknown temporal audit export role")
        return self.bridge._call("rhx_read", self.descriptor, {
            "op": "audit_temporal_" + role, "after": after, "limit": limit})

    def audit_rows(self, role, *, after=None, limit=128):
        """Complete native relation export; caller owns independent expectations."""
        return self.bridge._call("rhx_read", self.descriptor, {"op": "audit_rows",
            "role": role, "after": None if after is None else list(after), "limit": limit})

    def audit_blob(self, digest, *, offset=0, limit_bytes=1048576):
        return self.bridge._call("rhx_read", self.descriptor, {"op": "audit_blob",
            "digest": digest, "offset": offset, "limit_bytes": limit_bytes})
