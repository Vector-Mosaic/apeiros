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
import runpy
from pathlib import Path
import sqlite3
import stat
import unicodedata

from research_core import native_store
from research_core.json_support import loads_strict_json_object
from research_core.owner_content_index import Posting
from research_core.research_model import deep_thaw

PACKAGE = Path(__file__).parent.parent / "native_index_engine"
STORE_SCHEMA = Path(__file__).parents[1] / "research_core/native_store_schema.json"
EXPERIMENTAL_DDL = json.loads(STORE_SCHEMA.read_text(encoding="utf-8"))
MAIN_DDL = tuple(EXPERIMENTAL_DDL["main"])
TEMP_DDL = tuple(EXPERIMENTAL_DDL["temp"])
_IMPORT_JSON_BYTES = 64 * 1024 * 1024
_IMPORT_SOURCE_COUNT = 32
_NATIVE_STAGING_BUILD = "workstation_control.rh_staging_native_index_build.v1"
EXPERIMENTAL_LIMITS = (
    "Experimental native current/retained/temporal index; not a production index or full Store qualification.",
    "Historical-current reads require an explicitly introduced temporal manifest; non-temporal control imports cannot silently use retained filtering.",
    "Same-connection SQLite extension lifetime is implemented; no persistent service, pool or cross-connection cache is claimed.",
    "Request/source block bound is 64 MiB; finite native key envelope 16384 bytes covers the incumbent 4 KiB tuple-page profile, including flattened directory/posting keys. Large Capture descriptors and fields use authenticated chunks, not larger inline-page values.",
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


def _staging_library(receipt):
    """Check the current sealed staging product against the actual selected tree.

    source_identity owns the crate + canonical DDL closure and SQLite headers.
    Its old build entrypoint has a different toolchain. Only the identity
    function runs here, and the staging receipt keeps its own build identity.
    """
    release = receipt.get("release_sha")
    if (receipt.get("toolchain") != "1.97.1" or "library_path" in receipt
            or not isinstance(release, str) or not re.fullmatch(r"[0-9a-f]{40}", release)
            or not isinstance(receipt.get("archive_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", receipt["archive_sha256"])):
        raise ValueError("native staging receipt identity differs")
    library, digest = native_store.admitted_library()
    details = library.stat()
    if (library.parent.name != "native" or library.parent.parent.name != release
            or library.name != "librh_index_engine_prototype.so"
            or details.st_uid != 0 or stat.S_IMODE(details.st_mode) != 0o444
            or type(receipt.get("library_bytes")) is not int
            or details.st_size != receipt["library_bytes"] or digest != receipt.get("library_sha256")):
        raise ValueError("native staging library differs from its build receipt")
    tree = Path(__file__).resolve().parents[5]
    recipe = tree / "systems/workstation_control/ops/rust_index_prototype/build_recipe.py"
    if (recipe.is_symlink() or not recipe.is_file() or recipe.stat().st_nlink != 1
            or recipe.stat().st_size > 2 * 1024 * 1024
            or hashlib.sha256(recipe.read_bytes()).hexdigest() != receipt.get("identity_recipe_sha256")):
        raise ValueError("native staging identity recipe differs")
    identity = runpy.run_path(str(recipe))["source_identity"](tree, release)
    for name in ("release_sha", "target", "profile", "input_sha256", "manifest_sha256",
                 "lock_sha256", "sqlite_header_sha256", "sqlite_ext_header_sha256", "recipe_sha256"):
        field = "identity_recipe_sha256" if name == "recipe_sha256" else name
        if receipt.get(field) != identity[name]:
            raise ValueError(f"native staging {field} differs from selected source")
    return library, receipt


def _admitted_library():
    descriptor_path = os.environ.get("RH_INDEX_PROTOTYPE_DESCRIPTOR")
    if not descriptor_path:
        raise RuntimeError("fixed staging Rust build descriptor is required; no local compiler fallback")
    path = Path(descriptor_path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("prototype build descriptor is not an absolute ordinary file")
    if path.stat().st_size > 16384:
        raise ValueError("prototype build descriptor is oversized")
    receipt = loads_strict_json_object(path.read_bytes())
    if receipt.get("schema") == _NATIVE_STAGING_BUILD:
        return _staging_library(receipt)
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
    package = Path(__file__).parent.parent / "native_index_engine"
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
    if (STORE_SCHEMA.is_symlink() or not STORE_SCHEMA.is_file()
            or STORE_SCHEMA.stat().st_nlink != 1 or STORE_SCHEMA.stat().st_size > 2 * 1024 * 1024):
        raise ValueError("native canonical schema is absent or redirected")
    raw = STORE_SCHEMA.read_bytes()
    entries.append(["@research_core/native_store_schema.json", len(raw), hashlib.sha256(raw).hexdigest()])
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
        self.segmented = configured.get("format_id") == native_store.POSTING_SEGMENT_FORMAT_ID
        if self.build_receipt["schema"] == _NATIVE_STAGING_BUILD and not self.segmented:
            raise RuntimeError("native staging writer does not provide the selected segment format")
        self.profile_digest = configured["projection_profile_digest"]

    def _call(self, name, *arguments):
        return self._call_serialized(name, *(_json(argument) for argument in arguments))

    def _call_serialized(self, name, *arguments):
        # Closed symbols only; no arbitrary SQL, function or library selector.
        arity = {"rhx_configure": 1, "rhx_import": 1,
            "rhx_read": 2, "rhx_finalize": 2, "rhx_abort": 0, "rhx_stats": 0,
            "rhx_temporal_guard": 1}
        if arity.get(name) != len(arguments) or any(type(argument) is not str for argument in arguments):
            raise ValueError("unknown native fixture call")
        sql = f"SELECT {name}({','.join('?' for _ in arguments)})"
        return json.loads(self.connection.execute(sql, arguments).fetchone()[0])

    def save_content(self, previous, control, chunk=b""):
        """The production framed transport over this fixture-owned connection."""
        if type(control) is not dict or type(chunk) is not bytes or len(chunk) > 65536:
            raise ValueError("native save control/chunk transport differs")
        return json.loads(self.connection.execute(
            "SELECT rhx_save_content(?,?,?)",
            (_json(previous), _json(control), chunk),
        ).fetchone()[0])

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
        # Exercise the SAME ordinary-save producer as serving, including bounded
        # field chunks and native source/phase admission. Only the fixture's
        # external transaction/cut owner differs; no native test-mode bypass.
        from research_core.native_store import _apply_delta_stream
        if not self.connection.in_transaction:
            raise ValueError("native save requires the caller's Store transaction")
        cut = None if store_cut is None else _cut_envelope(store_cut,
            previous_name="previous", target_name="target")
        previous = self.descriptor
        self._previous = previous
        self.descriptor = validate_descriptor(
            _apply_delta_stream(self.bridge.save_content, previous, delta, store_cut=cut),
            projection_profile_digest=self.profile_digest,
        )
        if update_lifetime:
            self.retire_previous_root(previous)
        return self.descriptor

    def retire_previous_root(self, previous):
        if self._previous != previous:
            raise ValueError("native late finalization requires this operation's exact predecessor")
        self.bridge.finalize(previous, self.descriptor)
        self._previous = None

    def _pages(self, request, *, fetch_limit=None):
        while True:
            if fetch_limit is not None:
                demand = fetch_limit()
                if type(demand) is not int or demand < 1:
                    raise ValueError("native fetch demand must be a positive integer")
                request = {**request, "limit": min(128, demand)}
            page = self.bridge._call("rhx_read", self.descriptor, request)
            for row in page["items"]:
                yield self._posting(row)
            if not page["has_more"]:
                return
            if not page["items"] or page["next_after"] is None:
                raise ValueError("native continuation failed to advance")
            request = {**request, "after": page["next_after"]}

    def _posting(self, row):
        """Hydrate private physical continuations at the existing Posting boundary.

        Native transport stays bounded. The public Posting contract already owns
        the returned position tuple/metadata object; internal refs never escape.
        """
        if row is None:
            return None
        value = dict(row["value"])
        value["metadata"] = dict(value["metadata"])
        reference = value["metadata"].get("capture_descriptor")
        if reference is not None:
            if not isinstance(reference, dict) or reference.get("type") != "json-value-v2":
                raise ValueError("native Capture descriptor reference differs")
            body, offset, digest = bytearray(), 0, hashlib.sha256()
            while True:
                page = self.bridge._call("rhx_read", self.descriptor, {
                    "op": "json_value", "reference": reference,
                    "offset": offset, "limit_bytes": 65536})
                raw = bytes.fromhex(page["body_hex"])
                if (page["offset"] != offset or page["total_bytes"] != reference["utf8_bytes"]
                        or page["sha256"] != reference["sha256"] or not raw):
                    raise ValueError("native Capture descriptor page differs")
                digest.update(raw)
                body.extend(raw)
                offset += len(raw)
                if not page["has_more"]:
                    break
                if page["next_offset"] != offset:
                    raise ValueError("native Capture descriptor cursor differs")
            if offset != reference["utf8_bytes"] or digest.hexdigest() != reference["sha256"]:
                raise ValueError("native Capture descriptor commitment differs")
            value["metadata"]["capture_descriptor"] = json.loads(body)
        continuation = row.get("native_positions")
        if continuation is not None:
            positions = list(value["positions"])
            request = {"op": "field_positions", **continuation}
            while True:
                page = self.bridge._call("rhx_read", self.descriptor, request)
                if positions and page["positions"] and page["positions"][0] <= positions[-1]:
                    raise ValueError("native positional page did not advance")
                positions.extend(page["positions"])
                if not page["has_more"]:
                    break
                after = page["next_after"]
                if type(after) is not int or (request["after"] is not None and after <= request["after"]):
                    raise ValueError("native positional cursor did not advance")
                request = {**request, "after": after}
            value["positions"] = positions
        return _posting({"key": row["key"], "value": value})

    def postings(self, directory, *, after=None, reverse=False):
        return self._pages({"op": "postings", "directory": list(directory),
            "after": None if after is None else list(after), "reverse": reverse, "limit": 128})

    def posting(self, directory, key):
        return self._posting(self.bridge._call("rhx_read", self.descriptor,
            {"op": "posting", "directory": list(directory), "key": list(key)})["item"])

    def posting_at_or_before(self, directory, key):
        return self._posting(self.bridge._call("rhx_read", self.descriptor,
            {"op": "posting_at_or_before", "directory": list(directory), "key": list(key)})["item"])

    def search_field(self, *, directory_prefix, query, after=None, origin_commit_at_most=None,
                     fetch_limit=None):
        if origin_commit_at_most is None:
            raise ValueError("native fixture lexical read requires its exact source cut")
        return self._pages({"op": "search_field", "directory_prefix": list(directory_prefix),
            "query": query, "after": None if after is None else list(after),
            "origin_commit_at_most": origin_commit_at_most, "limit": 128}, fetch_limit=fetch_limit)

    def temporal_info(self):
        return self.bridge._call("rhx_read", self.descriptor, {"op": "temporal_info"})

    def inventory_at_cut(self, directory, cut, *, after=None):
        cut = _scientific_cut(cut)
        if (len(directory) != 6 or directory[0] != "owner_inventory"
                or directory[3] != "current_at_cut"):
            raise ValueError("native temporal inventory requires the current-at-cut owner directory")
        return self._pages({"op": "inventory_at_cut", "directory": list(directory),
            "cut": cut, "after": None if after is None else list(after), "limit": 128})

    def search_field_at_cut(self, *, directory_prefix, query, after=None, origin_commit_at_most=None,
                            fetch_limit=None):
        cut = _scientific_cut(origin_commit_at_most)
        if (len(directory_prefix) != 7 or directory_prefix[0] != "lexical"
                or directory_prefix[3] != "current_at_cut"):
            raise ValueError("native temporal lexical read requires the current-at-cut directory")
        return self._pages({"op": "search_field_at_cut", "directory_prefix": list(directory_prefix),
            "query": query, "after": None if after is None else list(after),
            "origin_commit_at_most": cut, "limit": 128}, fetch_limit=fetch_limit)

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

    def audit_content(self, source, kind, *, field=None, after=None, limit_bytes=65536):
        return self.bridge._call("rhx_read", self.descriptor, {"op": "audit_content",
            "source": source, "kind": kind, "field": field, "after": after,
            "limit_bytes": limit_bytes})
