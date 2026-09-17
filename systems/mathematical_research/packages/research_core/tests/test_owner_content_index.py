from __future__ import annotations

import hashlib
import base64
import json
import sqlite3
import sys
import time
import unittest
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import ExitStack, closing, contextmanager, nullcontext
from bisect import bisect_left, bisect_right
from itertools import chain, groupby, pairwise, zip_longest
from dataclasses import replace
from enum import Enum
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest import mock


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import owner_content_index as index_module  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402


PROFILE = hashlib.sha256(b"owner-content-index-unit-fixture").hexdigest()
PROJECT = "project.rh"
MISSION = "mission.index-fixture"


def _native_json_bytes(value):
    """Encode caller-proven builtin JSON, without domain normalization.

    Only strict-decoded trees (and closed, explicitly typed scalar records)
    qualify. This is not a validator or a replacement for canonical_json_bytes:
    domain mappings and non-string object keys still require its normalization.
    Keep these options byte-identical to that owner's final JSON encoding.
    """
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


class IndexIntegrityError(ValueError):
    pass


class _SourceFactoredSortedDiscriminator(index_module._SortedEntries):
    """Test-only source-grouped scratch encoding, not a projection replacement.

    Reuse the real sort's private disk lifecycle, tuple ordering and grouping.
    Each input group must have one exact shared source value. Full production
    validation and metadata comparison still run per posting; only repeated
    full-posting serialization/storage is avoided. The caller's small fixture
    supplies groups; this does not discover groups in arbitrary history.
    """

    _SOURCE_FIELDS = ("reference", "payload_digest", "origin_commit", "source_origin_commit", "metadata")

    def __init__(self, groups):
        super().__init__((), integrity_error=IndexIntegrityError)
        self._source_groups = groups
        self._sources = OrderedDict()

    @staticmethod
    def _same_json(left, right):
        # Preserve JSON scalar types/qualifications, not Python's True == 1.
        # Lists and tuples have the same production canonical JSON meaning.
        if isinstance(left, Mapping) and isinstance(right, Mapping):
            return (left.keys() == right.keys()
                    and all(_SourceFactoredSortedDiscriminator._same_json(left[key], right[key]) for key in left))
        if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
            return (len(left) == len(right)
                    and all(_SourceFactoredSortedDiscriminator._same_json(a, b) for a, b in zip(left, right)))
        return type(left) is type(right) and left == right and (type(left) is not float or repr(left) == repr(right))

    def __enter__(self):
        super().__enter__()
        try:
            connection = self._database()
            connection.execute("CREATE TABLE source_values (digest TEXT PRIMARY KEY, body TEXT NOT NULL) WITHOUT ROWID")
            for group in self._source_groups:
                iterator = iter(group)
                first = next(iterator, None)
                if first is None:
                    continue
                first_value = first[1].to_mapping()
                source = {name: first_value[name] for name in self._SOURCE_FIELDS}
                raw_source = canonical_json_bytes(source)
                digest = hashlib.sha256(raw_source).hexdigest()
                inserted = connection.execute(
                    "INSERT INTO source_values VALUES (?,?) ON CONFLICT DO NOTHING",
                    (digest, raw_source.decode("utf-8")),
                ).rowcount
                if not inserted:
                    previous = connection.execute("SELECT body FROM source_values WHERE digest=?", (digest,)).fetchone()
                    if previous is None or previous[0].encode("utf-8") != raw_source:
                        raise IndexIntegrityError("experimental scratch source collision")
                for directory, posting in chain((first,), iterator):
                    index_module._validate_directory_key(directory)
                    value = {"reference": posting.reference, "payload_digest": posting.payload_digest,
                             "origin_commit": posting.origin_commit,
                             "source_origin_commit": posting.origin_commit if posting.source_origin_commit is None else posting.source_origin_commit,
                             "metadata": posting.metadata, "positions": list(posting.positions),
                             "field_length": posting.field_length}
                    index_module._validate_posting_value(posting.key, value, directory)
                    if not self._same_json({name: value[name] for name in self._SOURCE_FIELDS}, source):
                        raise IndexIntegrityError("experimental scratch group mixes source values")
                    slim = {"source": digest, "positions": value["positions"], "field_length": value["field_length"]}
                    directory_sort = index_module._tuple_sort_key(directory)
                    posting_sort = index_module._tuple_sort_key(posting.key)
                    inserted = connection.execute(
                        "INSERT INTO entries VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
                        (directory_sort, posting_sort, canonical_json_bytes(directory).decode("utf-8"),
                         canonical_json_bytes(posting.key).decode("utf-8"), canonical_json_bytes(slim).decode("utf-8")),
                    ).rowcount
                    if not inserted:
                        previous = connection.execute(
                            "SELECT value_json FROM entries WHERE directory_sort=? AND posting_sort=?",
                            (directory_sort, posting_sort),
                        ).fetchone()
                        # Preserve the real sort's first-equal mapping rule,
                        # including equal values with different JSON scalars.
                        if previous is None or self._expand(previous[0]) != index_module.loads_strict_json_object(posting._canonical_bytes()):
                            raise IndexIntegrityError("owner content index: source rederivation has conflicting membership")
            connection.commit()
            self._source_groups = ()
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_exception):
        self._sources.clear()
        super().__exit__(*_exception)

    def _expand(self, raw):
        item = index_module.loads_strict_json_object(raw)
        source = self._sources.get(item["source"])
        if source is None:
            row = self._database().execute("SELECT body FROM source_values WHERE digest=?", (item["source"],)).fetchone()
            if row is None or hashlib.sha256(row[0].encode("utf-8")).hexdigest() != item["source"]:
                raise IndexIntegrityError("experimental scratch source is absent or changed")
            source = index_module.loads_strict_json_object(row[0])
            self._sources[item["source"]] = source
            if len(self._sources) > 64:
                self._sources.popitem(last=False)
        else:
            self._sources.move_to_end(item["source"])
        return {**source, "positions": item["positions"], "field_length": item["field_length"]}

    def _values(self, directory):
        for key, raw in self._database().execute(
            "SELECT key_json,value_json FROM entries WHERE directory_sort=? ORDER BY posting_sort",
            (index_module._tuple_sort_key(directory),),
        ):
            yield tuple(index_module.loads_strict_json(key)), self._expand(raw)

    def iter_entries(self):
        for directory, key, raw in self._database().execute(
            "SELECT directory_json,key_json,value_json FROM entries ORDER BY directory_sort,posting_sort"
        ):
            scope = tuple(index_module.loads_strict_json(directory))
            yield scope, index_module._posting_from_value(tuple(index_module.loads_strict_json(key)), self._expand(raw), scope)


class _PackedPostingDiscriminator:
    """Fixture-only physical comparison, deliberately not a second index engine.

    Leaves and source descriptors are authenticated and independently comparable
    with logical Postings. The small fixture's whole-directory manifest is read
    in full: it is NOT a production range index, query path or update algorithm.
    Source custody, migration, concurrency and physical SQLite IO are not tested.
    """

    _DOMAIN = "rh.test.packed-posting-discriminator.v1"

    def __init__(self, connection, *, leaf_bytes=4096):
        self.connection = connection
        self.leaf_bytes = leaf_bytes
        self.connection.execute(
            "CREATE TABLE packed_posting_experiment (digest TEXT PRIMARY KEY, kind TEXT, body TEXT)"
        )

    def _store(self, kind, **payload):
        body = {"domain": self._DOMAIN, "profile": PROFILE, "kind": kind, **payload}
        raw = canonical_json_bytes(body)
        digest = hashlib.sha256(raw).hexdigest()
        inserted = self.connection.execute(
            "INSERT INTO packed_posting_experiment VALUES (?,?,?) ON CONFLICT DO NOTHING",
            (digest, kind, raw.decode("utf-8")),
        ).rowcount
        if not inserted:
            previous = self.connection.execute(
                "SELECT body FROM packed_posting_experiment WHERE digest=?", (digest,),
            ).fetchone()
            if previous is None or previous[0].encode("utf-8") != raw:
                raise IndexIntegrityError("experimental object collision")
        return digest

    def _load(self, digest, kind):
        # Preserve the body-only fixture adapter; authentication and its byte
        # extent have one owner, shared with the growing candidate's cache.
        return self._load_record(digest, kind)[0]

    def _load_record(self, digest, kind):
        row = self.connection.execute(
            "SELECT kind,body FROM packed_posting_experiment WHERE digest=?", (digest,),
        ).fetchone()
        if row is None:
            raise IndexIntegrityError("experimental referenced object is absent")
        body = index_module.loads_strict_json_object(row[1])
        raw = _native_json_bytes(body)
        if (row[0] != kind or body.get("kind") != kind or body.get("domain") != self._DOMAIN
                or body.get("profile") != PROFILE or raw.decode("utf-8") != row[1]
                or hashlib.sha256(raw).hexdigest() != digest):
            raise IndexIntegrityError("experimental object authentication failed")
        return body, len(raw)

    def build(self, ordered):
        directories = []
        sources = OrderedDict()
        total = 0
        for directory, expected_count in ordered.groups():
            leaves = []
            items = []
            size = 0

            def flush():
                if not items:
                    return
                summary = {"first": items[0]["key"], "last": items[-1]["key"], "count": len(items)}
                leaf = self._store("leaf", scope=list(directory), entries=items, **summary)
                leaves.append({"digest": leaf, **summary})
                items.clear()

            for key, value in ordered._values(directory):
                index_module._validate_posting_value(key, value, directory)
                shared = {name: value[name] for name in (
                    "reference", "payload_digest", "origin_commit", "source_origin_commit", "metadata",
                )}
                encoded_source = canonical_json_bytes(shared)
                source = sources.get(encoded_source)
                if source is None:
                    source = self._store("source", value=shared)
                    sources[encoded_source] = source
                    if len(sources) > 512:
                        sources.popitem(last=False)
                else:
                    sources.move_to_end(encoded_source)
                item = {"key": list(key), "source": source, "positions": value["positions"],
                        "field_length": value["field_length"]}
                item_bytes = len(canonical_json_bytes(item))
                if items and size + item_bytes > self.leaf_bytes:
                    flush()
                    size = 0
                items.append(item)
                size += item_bytes
            flush()
            count = sum(leaf["count"] for leaf in leaves)
            if count != expected_count:
                raise IndexIntegrityError("experimental build cardinality differs")
            directories.append({"key": list(directory), "leaves": leaves, "count": count})
            total += count
        return self._store("manifest", directories=directories, count=len(directories), posting_count=total)

    def _manifest(self, root):
        body = self._load(root, "manifest")
        if (set(body) != {"domain", "profile", "kind", "directories", "count", "posting_count"}
                or not index_module._integer(body["count"])
                or not index_module._integer(body["posting_count"])):
            raise IndexIntegrityError("experimental manifest shape differs")
        previous = None
        total = 0
        for directory in body["directories"]:
            if (set(directory) != {"key", "leaves", "count"}
                    or not index_module._integer(directory["count"], 1)):
                raise IndexIntegrityError("experimental directory shape differs")
            key = tuple(directory["key"])
            index_module._validate_directory_key(key)
            if previous is not None and key <= previous:
                raise IndexIntegrityError("experimental directory order differs")
            previous = key
            last = None
            count = 0
            for leaf in directory["leaves"]:
                if set(leaf) != {"digest", "first", "last", "count"}:
                    raise IndexIntegrityError("experimental leaf summary shape differs")
                first, end = tuple(leaf["first"]), tuple(leaf["last"])
                if (not index_module._integer(leaf["count"], 1) or not index_module._digest(leaf["digest"])
                        or first > end
                        or (last is not None and first <= last)):
                    raise IndexIntegrityError("experimental leaf range/order/count differs")
                last = end
                count += leaf["count"]
            if count != directory["count"] or not count:
                raise IndexIntegrityError("experimental directory count differs")
            total += count
        if len(body["directories"]) != body["count"] or total != body["posting_count"]:
            raise IndexIntegrityError("experimental manifest count differs")
        return body

    def _leaf_entries(self, directory, summary, sources):
        leaf = self._load(summary["digest"], "leaf")
        if (set(leaf) != {"domain", "profile", "kind", "scope", "entries", "first", "last", "count"}
                or leaf["scope"] != directory["key"] or not leaf["entries"]
                or not index_module._integer(leaf["count"], 1)
                or leaf["count"] != len(leaf["entries"])
                or any(leaf[name] != summary[name] for name in ("first", "last", "count"))
                or leaf["first"] != leaf["entries"][0]["key"]
                or leaf["last"] != leaf["entries"][-1]["key"]):
            raise IndexIntegrityError("experimental leaf scope/range/count differs")
        previous = None
        scope = tuple(directory["key"])
        for item in leaf["entries"]:
            if set(item) != {"key", "source", "positions", "field_length"}:
                raise IndexIntegrityError("experimental posting shape differs")
            key = tuple(item["key"])
            if previous is not None and key <= previous:
                raise IndexIntegrityError("experimental posting order differs")
            previous = key
            source = sources.get(item["source"])
            if source is None:
                body = self._load(item["source"], "source")
                if set(body) != {"domain", "profile", "kind", "value"}:
                    raise IndexIntegrityError("experimental source shape differs")
                source = body["value"]
                sources[item["source"]] = source
                if len(sources) > 512:
                    sources.popitem(last=False)
            else:
                sources.move_to_end(item["source"])
            value = {**source, "positions": item["positions"], "field_length": item["field_length"]}
            yield scope, index_module._posting_from_value(key, value, scope)

    def iter_entries(self, root):
        sources = OrderedDict()
        manifest = self._manifest(root)
        for directory in manifest["directories"]:
            for leaf in directory["leaves"]:
                yield from self._leaf_entries(directory, leaf, sources)

    def postings(self, root, directory, after=None):
        # Keep the existing whole-manifest control traversal unchanged.
        manifest = self._manifest(root)
        for item in manifest["directories"]:
            if tuple(item["key"]) == directory:
                for leaf in item["leaves"]:
                    if after is None or tuple(leaf["last"]) > after:
                        for _scope, posting in self._leaf_entries(item, leaf, OrderedDict()):
                            if after is None or posting.key > after:
                                yield posting

    def posting(self, root, directory, key):
        return next((posting for posting in self.postings(root, directory) if posting.key == key), None)

    def replace_source(self, root, removals, additions):
        # Deliberately rebuild this small control, but charge authentication of
        # its actual old relation and exact delta application. The independent
        # expected relation must never be supplied as free update input.
        relation = {}
        for directory, posting in self.iter_entries(root):
            identity = (directory, posting.key)
            if identity in relation:
                raise IndexIntegrityError("experimental repeated old membership")
            relation[identity] = posting
        for removing, entries in ((True, removals), (False, additions)):
            for directory, posting in entries:
                index_module._validate_directory_key(directory)
                index_module._validate_posting_value(posting.key, posting.to_mapping(), directory)
                identity = (directory, posting.key)
                previous = relation.get(identity)
                if removing:
                    if previous is None or previous._canonical_bytes() != posting._canonical_bytes():
                        raise IndexIntegrityError("experimental replacement preimage differs")
                    del relation[identity]
                else:
                    if previous is not None:
                        raise IndexIntegrityError("experimental addition already exists")
                    relation[identity] = posting
        with index_module._SortedEntries(
            ((directory, posting) for (directory, _key), posting in relation.items()),
            integrity_error=IndexIntegrityError,
        ) as ordered:
            return self.build(ordered)

    def read_leaf(self, root, directory_ordinal, leaf_ordinal):
        # The complete manifest authentication is deliberately charged here;
        # this is not claimed to be an efficient production point/range lookup.
        manifest = self._manifest(root)
        directory = manifest["directories"][directory_ordinal]
        return tuple(self._leaf_entries(directory, directory["leaves"][leaf_ordinal], OrderedDict()))


class _MultiwayRangeDiscriminator:
    """Test-only byte-packed, growing COW pages; not a production codec.

    Operation-local reuse is bounded by count and encoded bytes. The fixture
    ordinary builder and explicit delta materialize small inputs/new objects;
    the occurrence bootstrap spills ordered rows and final-page frontiers.
    Large VALUES use authenticated chunk trees; oversized routing KEYS are not
    qualified here. Mutations write reachable staged objects; bulk construction
    writes final pages in the caller's transaction.
    """

    _OVERFLOW = ("overflow",)
    _SUMMARY = {"digest", "kind", "count", "first", "last", "height", "used_bytes"}
    _COMPACT_CODEC = "tuple-prefix-v1"
    _CHILD_FIELDS = ("digest", "kind", "count", "first", "last", "height", "used_bytes")
    _VALIDATION_FLAG_BYTES = len(canonical_json_bytes({"basic": False, "children": False, "native_json": False}))

    def __init__(self, packed, *, page_bytes=4096, position_mode="inline", inline_posting_leaves=False,
                 compact_page_keys=False):
        self.packed, self.page_bytes = packed, page_bytes
        # Comparison-only representation switch, never a production profile.
        # The default continues to encode precisely the existing membership.
        if position_mode not in {"inline", "shared", "oversized_exact", "oversized_compact"}:
            raise ValueError("experimental position mode is unknown")
        if type(inline_posting_leaves) is not bool:
            raise ValueError("experimental inline posting policy must be boolean")
        if type(compact_page_keys) is not bool:
            raise ValueError("experimental compact page policy must be boolean")
        self.position_mode = position_mode
        self.inline_posting_leaves = inline_posting_leaves
        self.compact_page_keys = compact_page_keys
        self._depth = 0
        self._cache, self._pending = OrderedDict(), {}
        self._cache_bytes = 0
        self.cache_items_limit, self.cache_bytes_limit = 128, 2 * 1024 * 1024
        self.peak_cache_items = self.peak_cache_bytes = 0
        self._bootstrap_scratch = None
        self._bootstrap_cursors = set()
        self._bootstrap_job = 0
        self.bootstrap_buffers = {}

    @contextmanager
    def _operation(self):
        self._depth += 1
        try:
            yield
        finally:
            self._depth -= 1
            if not self._depth:
                self._cache.clear()
                self._pending.clear()
                self._cache_bytes = 0

    def _cached(self, key):
        found = self._cache.get(key) if self._depth else None
        if found is not None:
            self._cache.move_to_end(key)
            return found[0]
        return None

    def _remember(self, key, value, size):
        if self._depth:
            if key in self._cache:
                self._cache_bytes -= self._cache.pop(key)[1]
            if size > self.cache_bytes_limit:
                return value
            self._cache[key] = (value, size)
            self._cache_bytes += size
            while len(self._cache) > self.cache_items_limit or self._cache_bytes > self.cache_bytes_limit:
                self._cache_bytes -= self._cache.popitem(last=False)[1][1]
            self.peak_cache_items = max(self.peak_cache_items, len(self._cache))
            self.peak_cache_bytes = max(self.peak_cache_bytes, self._cache_bytes)
        return value

    def _write(self, kind, references=(), **payload):
        if self._bootstrap_scratch is not None:
            # Bulk pages are final when sealed. Reuse the existing collision
            # owner, inside the caller's transaction; never commit here.
            self.bootstrap_buffers["pending_objects_peak"] = max(
                self.bootstrap_buffers["pending_objects_peak"], len(self._pending))
            return self.packed._store(kind, **payload)
        body = {"domain": self.packed._DOMAIN, "profile": PROFILE, "kind": kind, **payload}
        raw = canonical_json_bytes(body)
        digest = hashlib.sha256(raw).hexdigest()
        previous = self._pending.get(digest)
        if previous is not None and previous[1] != raw:
            raise IndexIntegrityError("experimental staged object collision")
        self._pending[digest] = (body, raw, tuple(references))
        return digest

    def _object(self, digest, kind):
        key = ("object", digest, kind)
        record = self._cached(key)
        if record is None:
            if digest in self._pending:
                body, raw, _references = self._pending[digest]
                if body["kind"] != kind:
                    raise IndexIntegrityError("experimental staged kind differs")
                size = len(raw)
                native_json = False  # Pending values can retain domain mappings.
            else:
                body, size = self.packed._load_record(digest, kind)
                native_json = True  # The strict decoder owns this builtin tree.
            # One body/validation record, not separate object/node/False/True
            # entries. Charge validation/provenance flags at their largest encoded
            # size; this is bounded encoded accounting, not a Python RSS claim.
            record = SimpleNamespace(body=body, basic=False, children=False, native_json=native_json, logical_body=None,
                cache_size=size + self._VALIDATION_FLAG_BYTES)
            self._remember(key, record, record.cache_size)
        return record

    def _load(self, digest, kind):
        return self._object(digest, kind).body

    def _commit(self, root):
        visited = set()

        def visit(digest):
            if digest in visited or digest not in self._pending:
                return
            visited.add(digest)
            body, raw, references = self._pending[digest]
            for reference in references:
                visit(reference)
            inserted = self.packed.connection.execute(
                "INSERT INTO packed_posting_experiment VALUES (?,?,?) ON CONFLICT DO NOTHING",
                (digest, body["kind"], raw.decode("utf-8")),
            ).rowcount
            if not inserted:
                previous = self.packed.connection.execute(
                    "SELECT kind,body FROM packed_posting_experiment WHERE digest=?", (digest,),
                ).fetchone()
                if previous != (body["kind"], raw.decode("utf-8")):
                    raise IndexIntegrityError("experimental persisted object collision")

        visit(root["digest"])
        return root

    def _encode(self, value):
        raw = canonical_json_bytes(value)
        if len(raw) <= self.page_bytes // 3:
            return {"inline": value}
        chunks = [((ordinal,), {"chunk": base64.b64encode(raw[offset:offset + self.page_bytes // 8]).decode("ascii")})
                  for ordinal, offset in enumerate(range(0, len(raw), self.page_bytes // 8))]
        return {"overflow": self._tree(self._OVERFLOW, chunks), "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest()}

    def _decode(self, value):
        if set(value) == {"inline"}:
            return value["inline"]
        if set(value) != {"overflow", "size", "sha256"}:
            raise IndexIntegrityError("experimental value reference shape differs")
        if not index_module._integer(value["size"]) or not index_module._digest(value["sha256"]):
            raise IndexIntegrityError("experimental overflow length/digest differs")
        key = ("value", value["overflow"]["digest"], value["sha256"], value["size"])
        decoded = self._cached(key)
        if decoded is None:
            chunks = []
            for ordinal, (index, item) in enumerate(self._items(value["overflow"], self._OVERFLOW)):
                if index != (ordinal,) or set(item) != {"chunk"}:
                    raise IndexIntegrityError("experimental overflow sequence differs")
                chunks.append(base64.b64decode(item["chunk"], validate=True))
            raw = b"".join(chunks)
            if len(raw) != value["size"] or hashlib.sha256(raw).hexdigest() != value["sha256"]:
                raise IndexIntegrityError("experimental overflow bytes differ")
            decoded = index_module.loads_strict_json_object(raw)
            self._remember(key, decoded, len(raw))
        return decoded

    def _seal(self, scope, kind, items, *, prepared=None):
        leaf = kind == "range-cell"
        field = "entries" if leaf else "children"
        if self.compact_page_keys:
            payload, used = self._compact_payload(kind, items, prepared=prepared)
        else:
            payload, used = {field: items}, len(canonical_json_bytes(items))
        if used > self.page_bytes:
            raise ValueError("experimental routing key exceeds page capacity")
        count = len(items) if leaf else sum(child["count"] for child in items)
        first = (items[0]["key"] if leaf else items[0]["first"]) if items else None
        last = (items[-1]["key"] if leaf else items[-1]["last"]) if items else None
        height = 0 if leaf else items[0]["height"] + 1
        references = []
        if leaf:
            for item in items:
                encoded = item["value"]
                if "overflow" in encoded:
                    references.append(encoded["overflow"]["digest"])
                value = self._decode(encoded)
                references.extend(self._value_references(scope, tuple(item["key"]), value))
        else:
            references.extend(child["digest"] for child in items)
        digest = self._write(kind, references, scope=list(scope), count=count, first=first, last=last,
                             height=height, used_bytes=used, **payload,
                             **({"page_codec": self._COMPACT_CODEC} if self.compact_page_keys else {}))
        return {"digest": digest, "kind": kind, "count": count, "first": first, "last": last,
                "height": height, "used_bytes": used}

    def _value_references(self, scope, key, value):
        # Only descendant discovery is overridable. Default envelopes, order,
        # overflow, validation, page mutation and commit remain the same owner.
        if scope == ():
            inline = self._inline_posting_entries(value, key)
            if inline is None:
                return [value["digest"]]
            return [reference for posting in inline for reference in self._posting_references(posting["value"])]
        if scope != self._OVERFLOW:
            return [value["source"]] + ([value["position_vector"]] if "position_vector" in value else [])
        return []

    @staticmethod
    def _page_key(value):
        # Check types BEFORE equality/common-prefix work: True is not revision1.
        if not isinstance(value, (list, tuple)) or any(
                type(part) is not str and not (type(part) is int and part >= 0) for part in value):
            raise IndexIntegrityError("experimental page key has invalid components")
        return tuple(value)

    @staticmethod
    def _common_key_prefix(left, right):
        width = 0
        for a, b in zip(left, right):
            if type(a) is not type(b) or a != b:
                break
            width += 1
        return left[:width]

    def _compact_profile(self, kind, item):
        leaf = kind == "range-cell"
        if not isinstance(item, dict) or set(item) != ({"key", "value"} if leaf else self._SUMMARY):
            raise IndexIntegrityError("experimental compact input shape differs")
        keys = [self._page_key(item["key"])] if leaf else [self._page_key(item[name]) for name in ("first", "last")]
        suffix_sizes, prefix_sizes = [], None
        for key in keys:
            lengths = [len(canonical_json_bytes(part)) for part in key]
            suffix, total = [0] * (len(key) + 1), sum(lengths)
            for width in range(len(key) + 1):
                suffix[width] = 2 + total + max(0, len(key) - width - 1)
                if width < len(key):
                    total -= lengths[width]
            suffix_sizes.append(suffix)
            if prefix_sizes is None:
                prefix_sizes, total = [2], 0
                for width, length in enumerate(lengths, 1):
                    total += length
                    prefix_sizes.append(2 + total + width - 1)
        static = (3 + len(canonical_json_bytes(item["value"])) if leaf else
                  8 + sum(len(canonical_json_bytes(item[name])) for name in self._CHILD_FIELDS if name not in {"first", "last"}))
        costs = [static + sum(sizes[width] for sizes in suffix_sizes)
                 for width in range(min(map(len, keys)) + 1)]
        prefix = keys[0]
        for key in keys[1:]:
            prefix = self._common_key_prefix(prefix, key)
        return SimpleNamespace(prefix=prefix, prefix_sizes=prefix_sizes, costs=costs)

    def _compact_state(self, kind, state, profile):
        if state is None:
            count, prefix, sizes, costs = 1, profile.prefix, profile.prefix_sizes, profile.costs
        else:
            count = state.count + 1
            prefix = self._common_key_prefix(state.prefix, profile.prefix)
            sizes = state.prefix_sizes
            costs = [a + b for a, b in zip(state.costs, profile.costs)]
        field = "entries" if kind == "range-cell" else "children"
        # Fixed JSON punctuation plus additive row/suffix lengths. No complete
        # candidate page is re-serialized on append or on each possible split.
        base = len('{"key_prefix":[],"' + field + '":[]}')
        size = base + sizes[len(prefix)] - 2 + costs[len(prefix)] + count - 1
        return SimpleNamespace(count=count, prefix=prefix, prefix_sizes=sizes, costs=costs, size=size)

    def _compact_payload(self, kind, items, *, prepared=None):
        # A finalized packing group already owns these exact row profiles.
        # Direct seals prepare once; neither path bypasses actual-byte checking.
        state = prepared
        if state is None:
            for item in items:
                state = self._compact_state(kind, state, self._compact_profile(kind, item))
        prefix = () if state is None else state.prefix
        width, leaf = len(prefix), kind == "range-cell"
        rows = ([[item["key"][width:], item["value"]] for item in items] if leaf else
                [[item[name][width:] if name in {"first", "last"} else item[name]
                  for name in self._CHILD_FIELDS] for item in items])
        payload = {"key_prefix": list(prefix), "entries" if leaf else "children": rows}
        actual = len(canonical_json_bytes(payload))
        if state is not None and actual != state.size:
            raise IndexIntegrityError("experimental compact size accounting differs")
        return payload, actual

    def _compact_groups(self, items, kind):
        previous, previous_state, current, state = None, None, [], None
        for item in items:
            profile = self._compact_profile(kind, item)
            alone = self._compact_state(kind, None, profile)
            if alone.size > self.page_bytes:
                raise ValueError("experimental routing key exceeds page capacity")
            proposed = self._compact_state(kind, state, profile)
            if current and proposed.size > self.page_bytes:
                if previous is not None:
                    yield [value for value, _profile in previous], previous_state
                previous, previous_state, current, state = current, state, [], None
                proposed = alone
            current.append((item, profile))
            state = proposed
            if self._bootstrap_scratch is not None:
                peak = state.size + (0 if previous_state is None else previous_state.size)
                self.bootstrap_buffers["tail_payload_bytes_peak"] = max(self.bootstrap_buffers["tail_payload_bytes_peak"], peak)
                self.bootstrap_buffers["tail_entries_peak"] = max(self.bootstrap_buffers["tail_entries_peak"],
                    len(current) + (0 if previous is None else len(previous)))
        if previous is not None:
            tail = previous + current
            suffix_states, suffix = [None] * (len(tail) + 1), None
            for ordinal in range(len(tail) - 1, -1, -1):
                suffix = self._compact_state(kind, suffix, tail[ordinal][1])
                suffix_states[ordinal] = suffix
            prefix, best = None, None
            for ordinal in range(1, len(tail)):
                prefix = self._compact_state(kind, prefix, tail[ordinal - 1][1])
                right = suffix_states[ordinal]
                if max(prefix.size, right.size) <= self.page_bytes:
                    choice = (abs(prefix.size - right.size), ordinal)
                    if best is None or choice < best[0]:
                        best = choice, prefix, right
            if best is not None:
                split = best[0][1]
                previous, current = tail[:split], tail[split:]
                previous_state, state = best[1:]
            yield [value for value, _profile in previous], previous_state
        if current:
            yield [value for value, _profile in current], state

    def _page_groups(self, items, kind=None, *, prepared=False):
        if self.compact_page_keys:
            for group, state in self._compact_groups(items, kind):
                yield (group, state) if prepared else group
            return
        # The only uncertain pages are the last completed page and its tail.
        # Earlier pages cannot participate in the existing final-pair balance.
        previous, previous_size, current, size = None, 0, [], 2
        for item in items:
            cost = len(canonical_json_bytes(item))
            if cost + 2 > self.page_bytes:
                raise ValueError("experimental routing key exceeds page capacity")
            if current and size + cost + 1 > self.page_bytes:
                if previous is not None:
                    yield (previous, None) if prepared else previous
                previous, previous_size = current, size
                current, size = [], 2
            size += cost + bool(current)
            current.append(item)
            if self._bootstrap_scratch is not None:
                sizes = size + previous_size
                self.bootstrap_buffers["tail_payload_bytes_peak"] = max(
                    self.bootstrap_buffers["tail_payload_bytes_peak"], sizes)
                self.bootstrap_buffers["tail_entries_peak"] = max(
                    self.bootstrap_buffers["tail_entries_peak"], len(current) + (0 if previous is None else len(previous)))
        # Balance the tail instead of permanently retaining a tiny final page.
        if previous is not None:
            tail = previous + current
            costs = [len(canonical_json_bytes(item)) for item in tail]
            total, prefix, possible = sum(costs), 0, []
            for i in range(1, len(tail)):
                prefix += costs[i - 1]
                left, right = prefix + i + 1, total - prefix + len(tail) - i + 1
                if max(left, right) <= self.page_bytes:
                    possible.append((abs(left - right), i))
            if possible:
                split = min(possible)[1]
                previous, current = tail[:split], tail[split:]
            yield (previous, None) if prepared else previous
        if current:
            yield (current, None) if prepared else current

    def _pack(self, scope, kind, items):
        return [self._seal(scope, kind, group, prepared=state)
                for group, state in self._page_groups(items, kind, prepared=True)]

    def _finish(self, scope, pages):
        if not pages:
            return self._seal(scope, "range-cell", [])
        while len(pages) > 1:
            parents = self._pack(scope, "range-branch", pages)
            if len(parents) >= len(pages):
                raise ValueError("experimental routing key prevents branching")
            pages = parents
        root = pages[0]
        while root["kind"] == "range-branch":
            children = self._node(root, scope)["children"]
            if len(children) != 1:
                break
            root = children[0]
        return root

    def _tree(self, scope, items):
        if self._bootstrap_scratch is not None:
            return self._bootstrap_tree(scope, items)
        return self._finish(scope, self._pack(scope, "range-cell", [
            {"key": list(key), "value": self._encode(value)} for key, value in items
        ]))

    def _bootstrap_tree(self, scope, items):
        # Level summaries spill into the SAME private sorted-input lifetime.
        # There is no full-level Python frontier or staged-object arena.
        scratch = self._bootstrap_scratch
        self._bootstrap_job += 1
        job, level, previous_count = self._bootstrap_job, 0, None
        values = ({"key": list(key), "value": self._encode(value)} for key, value in items)
        try:
            while True:
                count = 0
                kind = "range-cell" if level == 0 else "range-branch"
                for group, state in self._page_groups(values, kind, prepared=True):
                    page = self._seal(scope, kind, group, prepared=state)
                    scratch.execute("INSERT INTO occurrence_bootstrap_levels VALUES (?,?,?,?)",
                                    (job, level, count, canonical_json_bytes(page).decode("utf-8")))
                    count += 1
                self.bootstrap_buffers["level_rows_peak"] = max(self.bootstrap_buffers["level_rows_peak"], count)
                if level:
                    scratch.execute("DELETE FROM occurrence_bootstrap_levels WHERE job=? AND level=?", (job, level - 1))
                    if count >= previous_count:
                        raise ValueError("experimental routing key prevents branching")
                if not count:
                    return self._seal(scope, "range-cell", [])
                if count == 1:
                    raw = scratch.execute("SELECT body FROM occurrence_bootstrap_levels WHERE job=? AND level=?",
                                          (job, level)).fetchone()[0]
                    return index_module.loads_strict_json_object(raw)
                previous_count = count
                cursor = self._bootstrap_select("SELECT body FROM occurrence_bootstrap_levels WHERE job=? AND level=? ORDER BY ordinal",
                                                (job, level))
                values = (index_module.loads_strict_json_object(raw) for (raw,) in cursor)
                level += 1
        finally:
            scratch.execute("DELETE FROM occurrence_bootstrap_levels WHERE job=?", (job,))

    def _posting_references(self, encoded):
        value = self._decode(encoded)
        references = [value["source"]]
        if "overflow" in encoded:
            references.append(encoded["overflow"]["digest"])
        if "position_vector" in value:
            references.append(value["position_vector"])
        return references

    def _inline_posting_entries(self, value, scope):
        if "inline_postings" not in value:
            return None
        if (not self.inline_posting_leaves or set(value) != {"scope", "count", "inline_postings"}
                or value["scope"] != list(scope) or not index_module._integer(value["count"], 1)
                or not isinstance(value["inline_postings"], list)
                or len(canonical_json_bytes(value)) > self.page_bytes // 3):
            raise IndexIntegrityError("experimental inline posting binding or bytes differ")
        entries = value["inline_postings"]
        if (len(entries) != value["count"]
                or any(not isinstance(item, dict) or set(item) != {"key", "value"}
                       or not isinstance(item["key"], list) for item in entries)):
            raise IndexIntegrityError("experimental inline posting shape or count differs")
        keys = [tuple(item["key"]) for item in entries]
        revisioned = scope[0] != "current_field_presence"
        kind = scope[5] if revisioned else scope[3]
        if (any(len(key) != (3 if revisioned else 2) or key[0] != kind
                or not isinstance(key[1], str) or not key[1]
                or (revisioned and not index_module._integer(key[2])) for key in keys)
                or any(a >= b for a, b in pairwise(keys))):
            raise IndexIntegrityError("experimental inline posting order differs")
        return entries

    def _finalize_posting_tree(self, scope, root):
        if self.inline_posting_leaves and root["kind"] == "range-cell" and root["count"]:
            value = self._inline_posting_value(scope, self._node(root, scope)["entries"])
            if value is not None:
                return value
        return root

    def _inline_posting_value(self, scope, entries):
        if not self.inline_posting_leaves or not entries:
            return None
        # Count the COMPLETE canonical value. Stop at the existing threshold
        # instead of serializing an arbitrarily long candidate entry list.
        value = {"scope": list(scope), "count": len(entries), "inline_postings": []}
        size = len(canonical_json_bytes(value))
        if size > self.page_bytes // 3:
            return None
        for ordinal, entry in enumerate(entries):
            size += len(canonical_json_bytes(entry)) + bool(ordinal)
            if size > self.page_bytes // 3:
                return None
        value["inline_postings"] = entries
        self._inline_posting_entries(value, scope)
        # Same writer policy as tree finalization, not a new reader optimality
        # rule. The bounded value must remain inline in its directory page.
        if set(self._encode(value)) != {"inline"}:
            raise IndexIntegrityError("experimental inline posting value overflowed")
        return value

    def _posting_count(self, tree, scope):
        inline = self._inline_posting_entries(tree, scope)
        if inline is None:
            self._node(tree, scope)
        return tree["count"]

    def _posting_get(self, tree, scope, key):
        inline = self._inline_posting_entries(tree, scope)
        if inline is None:
            return self._get(tree, scope, key)
        item = next((item for item in inline if tuple(item["key"]) == key), None)
        return None if item is None else self._decode(item["value"])

    def _posting_items(self, tree, scope, after=None):
        inline = self._inline_posting_entries(tree, scope)
        if inline is None:
            yield from self._items(tree, scope, after)
        else:
            for item in inline:
                if after is None or tuple(item["key"]) > after:
                    yield tuple(item["key"]), self._decode(item["value"])

    def _node(self, root, scope, *, children=True):
        if (set(root) != self._SUMMARY or root["kind"] not in {"range-cell", "range-branch"}
                or not index_module._digest(root["digest"])
                or any(not index_module._integer(root[name]) for name in ("count", "height", "used_bytes"))):
            raise IndexIntegrityError("experimental multiway summary shape differs")
        record = self._object(root["digest"], root["kind"])
        body = record.body
        encode_size = _native_json_bytes if record.native_json else canonical_json_bytes
        leaf = root["kind"] == "range-cell"
        field = "entries" if leaf else "children"
        compact = "page_codec" in body or "key_prefix" in body
        if compact:
            if (not self.compact_page_keys or body.get("page_codec") != self._COMPACT_CODEC
                    or set(body) != (self._SUMMARY - {"digest"}) | {"domain", "profile", "scope", field, "page_codec", "key_prefix"}
                    or not isinstance(body["key_prefix"], list) or not isinstance(body[field], list)):
                raise IndexIntegrityError("experimental compact page codec or shape differs")
            if (body["scope"] != list(scope)
                    or any(body[name] != root[name] or type(body[name]) is not type(root[name])
                           for name in self._SUMMARY - {"digest"})):
                raise IndexIntegrityError("experimental multiway scope/summary differs")
            for name in ("first", "last"):
                if root[name] is not None:
                    self._page_key(root[name])
                if body[name] is not None:
                    self._page_key(body[name])
            if not record.basic:
                payload = {"key_prefix": body["key_prefix"], field: body[field]}
                if len(encode_size(payload)) != root["used_bytes"] or root["used_bytes"] > self.page_bytes:
                    raise IndexIntegrityError("experimental multiway page bytes differ")
            # Authenticate stored bytes first (_object), then reconstruct only
            # strict typed keys. Source/position/value codecs are unchanged.
            if record.logical_body is None:
                prefix = self._page_key(body["key_prefix"])
                items, common = [], None
                for row in body[field]:
                    if not isinstance(row, list) or len(row) != (2 if leaf else len(self._CHILD_FIELDS)):
                        raise IndexIntegrityError("experimental compact row arity differs")
                    if leaf:
                        if not isinstance(row[0], list) or not isinstance(row[1], dict):
                            raise IndexIntegrityError("experimental compact leaf row differs")
                        key = prefix + self._page_key(row[0])
                        item, keys = {"key": list(key), "value": row[1]}, (key,)
                    else:
                        item = dict(zip(self._CHILD_FIELDS, row))
                        keys = []
                        for name in ("first", "last"):
                            if not isinstance(item[name], list):
                                raise IndexIntegrityError("experimental compact child fence differs")
                            key = prefix + self._page_key(item[name])
                            item[name] = list(key)
                            keys.append(key)
                    for key in keys:
                        common = key if common is None else self._common_key_prefix(common, key)
                    items.append(item)
                if prefix != (() if common is None else common):
                    raise IndexIntegrityError("experimental compact prefix is not canonical")
                logical = {name: value for name, value in body.items() if name not in {"key_prefix", "page_codec"}}
                logical[field] = items
                record.logical_body = logical
                # Retain one record but charge BOTH physical and reconstructed
                # canonical byte extents, conservatively counting shared values
                # twice. An over-budget decoded view evicts the raw record too.
                record.cache_size += len(encode_size(logical))
                self._remember(("object", root["digest"], root["kind"]), record, record.cache_size)
            body = record.logical_body
        # A cached body never vouches for a newly supplied parent summary or
        # scope. Check this binding on EVERY call, including fully warm nodes.
        if (set(body) != (self._SUMMARY - {"digest"}) | {"domain", "profile", "scope", field}
                or body["scope"] != list(scope)
                or any(body[name] != root[name] or type(body[name]) is not type(root[name]) for name in self._SUMMARY - {"digest"})):
            raise IndexIntegrityError("experimental multiway scope/summary differs")
        items = body[field]
        if not record.basic:
            if not compact and (len(encode_size(items)) != root["used_bytes"] or root["used_bytes"] > self.page_bytes):
                raise IndexIntegrityError("experimental multiway page bytes differ")
            if leaf:
                keys = [tuple(item["key"]) for item in items]
                if (any(set(item) != {"key", "value"} for item in items) or root["height"] != 0
                        or len(keys) != root["count"] or any(a >= b for a, b in zip(keys, keys[1:]))
                        or root["first"] != (list(keys[0]) if keys else None)
                        or root["last"] != (list(keys[-1]) if keys else None)):
                    raise IndexIntegrityError("experimental multiway cell order/count differs")
                record.children = True  # A leaf has no additional child proof.
            else:
                if (not items or any(set(item) != self._SUMMARY or not item["count"] for item in items)
                        or any(item["height"] + 1 != root["height"] for item in items)
                        or any(tuple(a["last"]) >= tuple(b["first"]) for a, b in zip(items, items[1:]))
                        or sum(item["count"] for item in items) != root["count"]
                        or items[0]["first"] != root["first"] or items[-1]["last"] != root["last"]):
                    raise IndexIntegrityError("experimental multiway branch range/count differs")
            record.basic = True
        if children and not record.children:
            for child in items:
                self._node(child, scope, children=False)
            record.children = True  # Never promote after a failed child check.
        # Child visits can evict the parent. Re-admit this same record through
        # the one bounded cache; validation state has no separate retention.
        self._remember(("object", root["digest"], root["kind"]), record, record.cache_size)
        return body

    @staticmethod
    def _route(children, key):
        return max(0, bisect_right([tuple(child["first"]) for child in children], key) - 1)

    def _get(self, root, scope, key):
        body = self._node(root, scope)
        if root["kind"] == "range-cell":
            item = next((item for item in body["entries"] if tuple(item["key"]) == key), None)
            return None if item is None else self._decode(item["value"])
        return self._get(body["children"][self._route(body["children"], key)], scope, key)

    def _items(self, root, scope, after=None):
        body = self._node(root, scope)
        if root["kind"] == "range-cell":
            for item in body["entries"]:
                if after is None or tuple(item["key"]) > after:
                    yield tuple(item["key"]), self._decode(item["value"])
        else:
            for child in body["children"]:
                if after is None or tuple(child["last"]) > after:
                    yield from self._items(child, scope, after)

    def _seek(self, root, scope, key, *, reverse=False, strict=False):
        """Authenticated floor/lower bound; never restart an entry iterator."""
        body = self._node(root, scope)
        if root["kind"] == "range-cell":
            entries = body["entries"]
            keys = [tuple(item["key"]) for item in entries]
            if reverse:
                ordinal = (bisect_left(keys, key) if strict else bisect_right(keys, key)) - 1
            else:
                ordinal = bisect_right(keys, key) if strict else bisect_left(keys, key)
            if 0 <= ordinal < len(entries):
                return keys[ordinal], self._decode(entries[ordinal]["value"])
            return None
        children = reversed(body["children"]) if reverse else body["children"]
        for child in children:
            fence = tuple(child["first"] if reverse else child["last"])
            eligible = ((fence < key if strict else fence <= key) if reverse
                        else (fence > key if strict else fence >= key))
            if eligible:
                found = self._seek(child, scope, key, reverse=reverse, strict=strict)
                if found is not None:
                    return found
        return None

    def _rebalance(self, scope, pages):
        result = []
        for page in pages:
            result.append(page)
            while len(result) > 1 and min(result[-2]["used_bytes"], result[-1]["used_bytes"]) < self.page_bytes // 3:
                page, other = result[-2:]
                if page["kind"] != other["kind"] or page["height"] != other["height"]:
                    raise IndexIntegrityError("experimental sibling levels differ")
                field = "entries" if page["kind"] == "range-cell" else "children"
                repaired = self._pack(scope, page["kind"], self._node(page, scope)[field] + self._node(other, scope)[field])
                result[-2:] = repaired
                if len(repaired) > 1:
                    break  # An indivisible routing entry may limit occupancy.
        return result

    def _mutate_leaf_entries(self, entries, changes):
        # One mutation/preimage owner for ordinary and embedded leaves.
        values = {tuple(item["key"]): item["value"] for item in entries}
        for key, change in changes.items():
            previous = None if key not in values else self._decode(values[key])
            if callable(change):
                replacement = change(previous)
            else:
                expected, replacement = change
                if not _SourceFactoredSortedDiscriminator._same_json(previous, expected):
                    raise IndexIntegrityError("experimental replacement preimage differs")
            if replacement is None:
                values.pop(key, None)
            else:
                values[key] = self._encode(replacement)
        return [{"key": list(key), "value": value} for key, value in sorted(values.items())]

    def _update(self, root, scope, changes):
        if not changes:
            return [root]
        body = self._node(root, scope)
        if root["kind"] == "range-cell":
            items = self._mutate_leaf_entries(body["entries"], changes)
            return [root] if items == body["entries"] else self._pack(scope, "range-cell", items)
        children = body["children"]
        batches = [{} for _child in children]
        for key, change in changes.items():
            batches[self._route(children, key)][key] = change
        pages = [page for child, batch in zip(children, batches) for page in self._update(child, scope, batch)]
        return self._pack(scope, "range-branch", self._rebalance(scope, pages))

    def _position_payload(self, positions):
        exact = {"positions": positions}
        raw = canonical_json_bytes(exact)
        if self.position_mode == "shared":
            return exact, raw
        if self.position_mode == "inline" or len(raw) <= self.page_bytes // 3:
            return None
        if self.position_mode == "oversized_compact":
            runs = []
            for previous, position in pairwise(positions):
                gap = position - previous
                if runs and runs[-1][0] == gap:
                    runs[-1][1] += 1
                else:
                    runs.append([gap, 1])
            compact = {"first": positions[0], "count": len(positions), "gaps": runs}
            encoded = canonical_json_bytes(compact)
            # This compares complete vector payloads, not envelopes, graph
            # shape or total storage. Equality deliberately retains exact.
            if len(encoded) < len(raw):
                return compact, encoded
        return exact, raw

    @staticmethod
    def _expand_position_runs(first, runs):
        positions = [first]
        for gap, count in runs:
            positions.extend(first + gap * ordinal for ordinal in range(1, count + 1))
            first += gap * count
        return positions

    def _vector_positions(self, decoded, scope, field_length):
        if not isinstance(decoded, dict):
            raise IndexIntegrityError("experimental position vector payload differs")
        if set(decoded) == {"positions"}:
            return decoded["positions"]
        if self.position_mode != "oversized_compact" or set(decoded) != {"first", "count", "gaps"}:
            raise IndexIntegrityError("experimental position vector payload differs")
        first, count, runs = decoded["first"], decoded["count"], decoded["gaps"]
        # Every shape, count, run and field bound is checked before allocation
        # proportional to the decoded count. No scientific field-size cap.
        if (scope[0] != "lexical" or not index_module._integer(field_length, len(scope[-1]))
                or not index_module._integer(first) or not index_module._integer(count, 1)
                or count > field_length - len(scope[-1]) + 1 or not isinstance(runs, list)):
            raise IndexIntegrityError("experimental compact positions exceed their field")
        total, last, previous_gap = 1, first, None
        for run in runs:
            if (not isinstance(run, list) or len(run) != 2
                    or any(not index_module._integer(item, 1) for item in run)
                    or run[0] == previous_gap):
                raise IndexIntegrityError("experimental compact position runs are noncanonical")
            gap, repetitions = run
            total += repetitions
            last += gap * repetitions
            if total > count or last + len(scope[-1]) > field_length:
                raise IndexIntegrityError("experimental compact positions exceed their field")
            previous_gap = gap
        if total != count or last + len(scope[-1]) > field_length:
            raise IndexIntegrityError("experimental compact position count or bound differs")
        return self._expand_position_runs(first, runs)

    def _factor(self, value):
        source = {name: value[name] for name in _SourceFactoredSortedDiscriminator._SOURCE_FIELDS}
        raw = canonical_json_bytes(source)
        key = ("source-write", raw)
        digest = self._cached(key)
        if digest is None:
            encoded = self._encode(source)
            references = (encoded["overflow"]["digest"],) if "overflow" in encoded else ()
            digest = self._write("range-source", references, value=encoded)
            self._remember(key, digest, len(raw) + len(digest))
        if self.position_mode == "inline":
            return {"source": digest, "positions": value["positions"], "field_length": value["field_length"]}
        payload = self._position_payload(value["positions"])
        if payload is None:
            return {"source": digest, "positions": value["positions"], "field_length": value["field_length"]}
        vector, vector_raw = payload
        vector_key = ("position-write", vector_raw)
        vector_digest = self._cached(vector_key)
        if vector_digest is None:
            encoded = self._encode(vector)
            references = (encoded["overflow"]["digest"],) if "overflow" in encoded else ()
            vector_digest = self._write("range-position-vector", references, value=encoded)
            self._remember(vector_key, vector_digest, len(vector_raw) + len(vector_digest))
        # Length belongs to this qualified field occurrence, not the reusable
        # vector: unchanged positions may survive an append in a new revision.
        return {"source": digest, "position_vector": vector_digest, "field_length": value["field_length"]}

    def _posting(self, scope, key, value):
        external = "position_vector" in value
        position_field = "position_vector" if external else "positions"
        if (set(value) != {"source", position_field, "field_length"}
                or (self.position_mode == "inline" and external)
                or (self.position_mode == "shared" and not external)):
            raise IndexIntegrityError("experimental range membership shape differs")
        source = self._load(value["source"], "range-source")
        if set(source) != {"domain", "profile", "kind", "value"}:
            raise IndexIntegrityError("experimental range source shape differs")
        if external:
            if not index_module._digest(value["position_vector"]):
                raise IndexIntegrityError("experimental position vector reference differs")
            vector = self._load(value["position_vector"], "range-position-vector")
            if set(vector) != {"domain", "profile", "kind", "value"}:
                raise IndexIntegrityError("experimental position vector shape differs")
            decoded = self._decode(vector["value"])
            positions = self._vector_positions(decoded, scope, value["field_length"])
        else:
            positions = value["positions"]
        # The reader validates representation grammar and scientific meaning,
        # not whether this authenticated value was the writer's cheapest one.
        # Re-running the size chooser would re-encode every absolute vector.
        return index_module._posting_from_value(key, {
            **self._decode(source["value"]), "positions": positions, "field_length": value["field_length"],
        }, scope)

    def build(self, ordered):
        with self._operation():
            directories = []
            for directory, _count in ordered.groups():
                values = [(key, self._factor(value)) for key, value in ordered._values(directory)]
                if self.inline_posting_leaves:
                    entries = [{"key": list(key), "value": self._encode(value)} for key, value in values]
                    subtree = self._inline_posting_value(directory, entries)
                    if subtree is None:
                        subtree = self._finish(directory, self._pack(directory, "range-cell", entries))
                else:
                    subtree = self._tree(directory, values)
                directories.append((directory, subtree))
            return self._commit(self._tree((), directories))

    def posting(self, root, directory, key):
        with self._operation():
            index_module._validate_directory_key(directory)
            subtree = self._get(root, (), directory)
            value = None if subtree is None else self._posting_get(subtree, directory, key)
            return None if value is None else self._posting(directory, key, value)

    def postings(self, root, directory, after=None):
        with self._operation():
            index_module._validate_directory_key(directory)
            subtree = self._get(root, (), directory)
            if subtree is not None:
                for key, value in self._posting_items(subtree, directory, after):
                    yield self._posting(directory, key, value)

    def iter_entries(self, root):
        with self._operation():
            for directory, subtree in self._items(root, ()):
                index_module._validate_directory_key(directory)
                for key, value in self._posting_items(subtree, directory):
                    yield directory, self._posting(directory, key, value)

    def replace_source(self, root, removals, additions):
        with self._operation():
            changes = {}
            for removing, entries in ((True, removals), (False, additions)):
                for directory, posting in entries:
                    index_module._validate_directory_key(directory)
                    value = posting.to_mapping()
                    index_module._validate_posting_value(posting.key, value, directory)
                    group = changes.setdefault(directory, {})
                    if removing:
                        if posting.key in group:
                            raise IndexIntegrityError("experimental duplicate removal")
                        group[posting.key] = (self._factor(value), None)
                    else:
                        before, pending = group.get(posting.key, (None, None))
                        if pending is not None:
                            raise IndexIntegrityError("experimental duplicate addition")
                        group[posting.key] = (before, self._factor(value))

            def replace_directory(previous, directory, delta):
                if self.inline_posting_leaves:
                    entries = [] if previous is None else self._inline_posting_entries(previous, directory)
                    if entries is None and previous["kind"] == "range-cell":
                        entries = self._node(previous, directory)["entries"]
                    if entries is not None:
                        items = self._mutate_leaf_entries(entries, delta)
                        if not items:
                            return None
                        inline = self._inline_posting_value(directory, items)
                        if inline is not None:
                            return inline
                        if previous is not None and items == entries:
                            return previous
                        return self._finish(directory, self._pack(directory, "range-cell", items))
                before = previous if previous is not None else self._tree(directory, [])
                after = self._finish(directory, self._update(before, directory, delta))
                return self._finalize_posting_tree(directory, after) if after["count"] else None

            batch = {directory: (lambda previous, d=directory, delta=delta: replace_directory(previous, d, delta))
                     for directory, delta in changes.items()}
            return self._commit(self._finish((), self._update(root, (), batch)))


class _OccurrenceRangeDiscriminator(_MultiwayRangeDiscriminator):
    """Small test-only occurrence/presence comparison, using the ONE page writer.

    Inputs are qualified sources, including inventory even for empty fields.
    Explicit source deltas/largest maps materialize; bootstrap and
    complete audit spill whole-history ordering into private scratch. Test
    source oracles still materialize fixtures. No production custody claim.
    """

    _ROOT = ("occurrence-experiment",)
    _NAMES = ("current", "events", "heads", "occurrences", "ordinary")

    def __init__(self, packed, *, page_bytes=4096, compact_page_keys=False):
        super().__init__(packed, page_bytes=page_bytes, position_mode="oversized_compact",
                         compact_page_keys=compact_page_keys)

    def _scope(self, name):
        return () if name == "ordinary" else self._ROOT + (name,)

    def _value_references(self, scope, key, value):
        if scope == self._ROOT:
            if key not in tuple((name,) for name in self._NAMES):
                raise IndexIntegrityError("experimental occurrence root name differs")
            return [value["digest"]]
        if scope == self._scope("occurrences"):
            return [value["source"], value["map"]["digest"]]
        if scope[:1] == ("occurrence-field-map",) or scope in (
                self._scope("current"), self._scope("events"), self._scope("heads")):
            return []
        return super()._value_references(scope, key, value)

    def _commit(self, root):
        # The unchanged nonlexical writer runs nested in this operation. Its
        # pages join the final root's reachability; no separate publication.
        return root if self._depth > 1 else super()._commit(root)

    def _roots(self, root):
        values = dict(self._items(root, self._ROOT))
        if set(values) != {(name,) for name in self._NAMES}:
            raise IndexIntegrityError("experimental occurrence manifest differs")
        return {name: values[(name,)] for name in self._NAMES}

    @staticmethod
    def _owner(directory, key):
        return (directory[1], directory[2], directory[4], directory[5], key[1])

    @staticmethod
    def _map_scope(owner):
        return ("occurrence-field-map",) + owner

    @staticmethod
    def _inverse(directory):
        return directory[1:3] + directory[4:]

    @staticmethod
    def _source_value(value, *, inventory=False):
        source = {name: value[name] for name in _SourceFactoredSortedDiscriminator._SOURCE_FIELDS}
        if inventory:
            source["metadata"] = {name: item for name, item in source["metadata"].items()
                                  if name != "capture_descriptor"}
        return source

    def _source_groups(self, collections):
        from research_core.owner_content_access import SourceProjection, source_descriptor_entries

        groups, ordinary, seen = {}, [], set()
        for selected, sources in collections:
            for source in sources:
                if not isinstance(source, SourceProjection):
                    raise IndexIntegrityError("experimental update requires source projections")
                # Presence is derived once per SOURCE, never once per variant.
                for directory, posting in source_descriptor_entries(source, selected):
                    key = (directory, posting.key)
                    if key in seen:
                        raise IndexIntegrityError("experimental duplicate source membership")
                    seen.add(key)
                    ordinary.append((directory, posting))
                    if directory[0] != "owner_inventory":
                        continue
                    identity = self._owner(directory, posting.key) + (posting.key[2],)
                    value = posting.to_mapping()
                    groups[(identity, selected)] = SimpleNamespace(
                        inventory=posting, source=self._source_value(value, inventory=True),
                        fields={name: text.casefold() for name, text in source.fields[directory[4]].items()})
        return groups, ordinary

    def _binding(self, value, identity, *, authenticate=True):
        if (len(identity) != 6 or any(not isinstance(part, str) or not part for part in identity[:-1])
                or not index_module._integer(identity[-1])
                or not isinstance(value, dict)
                or set(value) != {"source", "map", "lengths", "current", "retained"}
                or not index_module._digest(value["source"])
                or not isinstance(value["map"], dict) or set(value["map"]) != self._SUMMARY
                or type(value["current"]) is not bool or type(value["retained"]) is not bool
                or not (value["current"] or value["retained"])
                or not isinstance(value["lengths"], dict)
                or any(field not in index_module.SEARCH_FIELDS or not index_module._integer(length, 1)
                       for field, length in value["lengths"].items())):
            raise IndexIntegrityError("experimental occurrence binding differs")
        if not authenticate:
            return None  # Seek reads the authenticated binding, not its bodies.
        self._node(value["map"], self._map_scope(identity[:-1]))
        source = self._load(value["source"], "range-source")
        if set(source) != {"domain", "profile", "kind", "value"}:
            raise IndexIntegrityError("experimental occurrence source shape differs")
        return self._decode(source["value"])

    def _map_values(self, value, owner):
        if value is None:
            return {}
        root, scope = value["map"], self._map_scope(owner)
        # A warm derived map never validates a newly supplied summary/scope.
        # Its prior COMPLETE traversal is reusable only inside this operation,
        # in the SAME bounded LRU as authenticated bodies/overflow values.
        self._node(root, scope)
        key = ("occurrence-map", scope, root["digest"])
        values = self._cached(key)
        if values is None:
            values = MappingProxyType(dict(self._items(root, scope)))
            size = len(canonical_json_bytes([scope, root, list(values.items())]))
            self._remember(key, values, size)
        return values

    def _prepared_occurrence(self, identity, value):
        # This record belongs to the current call frame, not another cache or
        # authority. Full maps are admitted (or refused) by _map_values above.
        return SimpleNamespace(identity=identity, value=value, source=self._binding(value, identity),
                               facts=self._map_values(value, identity[:-1]))

    def _logical_scopes(self, prepared, selections):
        identity, value, source = prepared.identity, prepared.value, prepared.source
        owner = identity[:-1]
        for (field, gram), payload in prepared.facts.items():
            directory = ("lexical", owner[0], owner[1], selections[0], owner[2], owner[3], field, gram)
            index_module._validate_directory_key(directory)
            if field not in value["lengths"]:
                raise IndexIntegrityError("experimental field lacks its occurrence length")
            positions = self._vector_positions(payload, directory, value["lengths"][field])
            for selected in selections:
                scoped = directory[:3] + (selected,) + directory[4:]
                index_module._validate_directory_key(scoped)
                # Keep full validation and detached metadata for EACH outward
                # Posting/scope; only the authenticated map and expansion are
                # shared. A consumer cannot mutate another scope's metadata.
                yield scoped, index_module._posting_from_value((owner[3], owner[4], identity[-1]),
                    {**source, "positions": positions, "field_length": value["lengths"][field]}, scoped)

    def _inventory_at(self, roots, prepared, selected):
        identity, owner = prepared.identity, prepared.identity[:-1]
        inventory = ("owner_inventory", owner[0], owner[1], selected, owner[2], owner[3])
        posting = super().posting(roots["ordinary"], inventory, (owner[3], owner[4], identity[-1]))
        if posting is None:
            raise IndexIntegrityError("experimental occurrence inventory is absent")
        # The ordinary reader already performed the full inventory validator.
        # Every lexical Posting below derives from this exact bound source;
        # comparing it once replaces reserializing that source for every gram.
        if not _SourceFactoredSortedDiscriminator._same_json(
                self._source_value(posting.to_mapping(), inventory=True), prepared.source):
            raise IndexIntegrityError("experimental source group mixes qualifications")
        return inventory, posting

    def _assert_source_fields(self, prepared, fields, selected, *, reason="source audit"):
        """Fresh source derivation shared by preimages and independent audit.

        Callers supply their own source fields. This checks logical equality,
        not writer-optimal encoding: authenticated absolute and compact vectors
        may represent the same positions. No outward lexical Posting is needed.
        """
        identity, binding = prepared.identity, prepared.value
        expected_lengths, lexical_count = {}, 0
        for field, length, grams in index_module._field_gram_positions(fields):
            if grams:
                expected_lengths[field] = length
            for gram, wanted in grams.items():
                directory = ("lexical", identity[0], identity[1], selected, identity[2], identity[3], field, gram)
                index_module._validate_directory_key(directory)
                payload = prepared.facts.get((field, gram))
                if payload is None:
                    raise IndexIntegrityError(f"experimental {reason} omitted a source gram")
                positions = self._vector_positions(payload, directory, length)
                # Equality to independently derived valid offsets also checks
                # the absolute codec's types, strict order and field bounds.
                if (not isinstance(positions, list) or len(positions) != len(wanted)
                        or any(type(found) is not int or found != required for found, required in zip(positions, wanted))):
                    raise IndexIntegrityError(f"experimental {reason} positions differ")
                lexical_count += 1
            positions = wanted = payload = None
            del grams
        if (lexical_count != len(prepared.facts)
                or canonical_json_bytes(binding["lengths"]) != canonical_json_bytes(expected_lengths)):
            raise IndexIntegrityError(f"experimental {reason} field coverage differs")
        return lexical_count

    def _edit(self, root, scope, changes):
        return self._finish(scope, self._update(root, scope, changes)) if changes else root

    def build(self, inventory):
        """Bootstrap directly from caller-qualified source projections.

        Disk rows coalesce exact projected occurrences, not expanded lexical
        Postings. The independent audit rederives its own source relation.
        """
        from research_core.owner_content_access import SourceProjection, source_descriptor_entries

        if not self.packed.connection.in_transaction:
            raise IndexIntegrityError("experimental bootstrap requires the caller transaction")
        if self._depth or self._pending or self._bootstrap_scratch is not None:
            raise IndexIntegrityError("experimental bootstrap requires its own operation")
        self.bootstrap_buffers = {"source_groups": 0, "source_group_logical_memberships_peak": 0,
            "source_input_encoded_bytes_peak": 0, "tail_payload_bytes_peak": 0,
            "tail_entries_peak": 0, "level_rows_peak": 0, "pending_objects_peak": 0,
            "logical_memberships": 0}
        with index_module._SortedEntries((), integrity_error=IndexIntegrityError) as ordered:
            scratch, created = ordered._database(), []
            try:
                definitions = {
                    "occurrence_bootstrap_input": "identity_sort BLOB PRIMARY KEY, identity_json TEXT, source_json TEXT, fields_json TEXT, inventory_json TEXT, is_current INTEGER, is_retained INTEGER",
                    "occurrence_bootstrap_rows": "role TEXT, scope_sort BLOB, key_sort BLOB, scope_json TEXT, key_json TEXT, value_json TEXT, PRIMARY KEY(role,scope_sort,key_sort)",
                    "occurrence_bootstrap_levels": "job INTEGER, level INTEGER, ordinal INTEGER, body TEXT, PRIMARY KEY(job,level,ordinal)",
                }
                for name, columns in definitions.items():
                    scratch.execute(f"CREATE TABLE {name} ({columns}) WITHOUT ROWID")
                    created.append(name)
                with self._operation():
                    self._bootstrap_scratch = scratch
                    # Arbitrary source order becomes typed owner/variant/
                    # occurrence order on disk. Presence is once per SOURCE.
                    for selected, source in inventory:
                        if not isinstance(source, SourceProjection):
                            raise IndexIntegrityError("experimental bootstrap requires source projections")
                        for directory, posting in source_descriptor_entries(source, selected):
                            value = posting.to_mapping()
                            self._bootstrap_row("ordinary", directory, posting.key, self._factor(value))
                            if directory[0] != "owner_inventory":
                                continue
                            identity = self._owner(directory, posting.key) + (posting.key[2],)
                            identity_sort = index_module._tuple_sort_key(identity)
                            source_json = canonical_json_bytes(self._source_value(value, inventory=True)).decode("utf-8")
                            fields_json = canonical_json_bytes({name: text.casefold()
                                for name, text in source.fields[directory[4]].items()}).decode("utf-8")
                            inventory_json = canonical_json_bytes(value).decode("utf-8")
                            flags = (int(selected == "current_at_cut"), int(selected == "retained_history"))
                            previous = scratch.execute("SELECT source_json,fields_json,inventory_json FROM occurrence_bootstrap_input "
                                "WHERE identity_sort=?", (identity_sort,)).fetchone()
                            if previous is None:
                                scratch.execute("INSERT INTO occurrence_bootstrap_input VALUES (?,?,?,?,?,?,?)",
                                    (identity_sort, canonical_json_bytes(identity).decode("utf-8"),
                                     source_json, fields_json, inventory_json, *flags))
                            elif previous != (source_json, fields_json, inventory_json):
                                raise IndexIntegrityError("experimental source occurrence qualifications differ")
                            else:
                                # Same-scope equal inputs coalesce, just as the
                                # old sorted logical relation did. Conflicting
                                # duplicates never overwrite their preimage.
                                scratch.execute("UPDATE occurrence_bootstrap_input SET is_current=MAX(is_current,?),"
                                    "is_retained=MAX(is_retained,?) WHERE identity_sort=?", (*flags, identity_sort))
                    self.bootstrap_buffers["logical_memberships"] = scratch.execute(
                        "SELECT COUNT(*) FROM occurrence_bootstrap_rows WHERE role='ordinary'").fetchone()[0]
                    source = posting = value = source_json = fields_json = inventory_json = previous = None
                    rows = self._bootstrap_select("SELECT identity_json,source_json,fields_json,inventory_json,is_current,is_retained "
                        "FROM occurrence_bootstrap_input ORDER BY identity_sort")
                    prior_owner, prior_presence, current_seen = None, set(), False
                    for identity_raw, source_raw, fields_raw, inventory_raw, current, retained in rows:
                        identity = tuple(index_module.loads_strict_json(identity_raw))
                        owner = identity[:-1]
                        if owner != prior_owner:
                            prior_owner, prior_presence, current_seen = owner, set(), False
                        source_value = index_module.loads_strict_json_object(source_raw)
                        source_digest = self._factor({**source_value, "positions": [], "field_length": None})["source"]
                        fields = index_module.loads_strict_json_object(fields_raw)
                        lengths, facts = {}, {}
                        for field, length, grams in index_module._field_gram_positions(fields):
                            if grams:
                                lengths[field] = length
                            for gram, absolute in grams.items():
                                index_module._validate_directory_key(("lexical", owner[0], owner[1],
                                    "current_at_cut" if current else "retained_history", owner[2], owner[3], field, gram))
                                payload = self._position_payload(absolute)
                                facts[(field, gram)] = {"positions": absolute} if payload is None else payload[0]
                            absolute = payload = None
                            del grams
                        count = (len(facts) + 1) * (current + retained)
                        self.bootstrap_buffers["source_groups"] += 1
                        self.bootstrap_buffers["source_group_logical_memberships_peak"] = max(
                            self.bootstrap_buffers["source_group_logical_memberships_peak"], count)
                        self.bootstrap_buffers["source_input_encoded_bytes_peak"] = max(
                            self.bootstrap_buffers["source_input_encoded_bytes_peak"],
                            sum(len(raw.encode("utf-8")) for raw in (identity_raw, source_raw, fields_raw, inventory_raw)))
                        self.bootstrap_buffers["logical_memberships"] += len(facts) * (current + retained)
                        map_root = self._tree(self._map_scope(owner), sorted(facts.items()))
                        binding = {"source": source_digest, "map": map_root, "lengths": lengths,
                                   "current": bool(current), "retained": bool(retained)}
                        self._bootstrap_row("occurrences", self._scope("occurrences"), identity, binding)
                        if current:
                            if current_seen:
                                raise IndexIntegrityError("experimental owner has multiple current heads")
                            current_seen = True
                            self._bootstrap_row("heads", self._scope("heads"), owner, {"revision": identity[-1]})
                            for field, gram in facts:
                                self._bootstrap_row("current", self._scope("current"),
                                    owner[:4] + (field, gram, owner[4]), {"present": True})
                        if retained:
                            for field, gram in prior_presence ^ facts.keys():
                                self._bootstrap_row("events", self._scope("events"),
                                    owner[:4] + (field, gram, owner[4], identity[-1]), {"present": (field, gram) in facts})
                            prior_presence = set(facts)
                        del source_value, fields, lengths, facts, absolute, payload, binding
                    # Ordinary inventory/presence uses the same physical
                    # directory/posting codec, exact keys and source factoring.
                    for (raw_scope,) in self._bootstrap_select("SELECT scope_json FROM occurrence_bootstrap_rows "
                            "WHERE role='ordinary' GROUP BY scope_sort ORDER BY scope_sort"):
                        directory = tuple(index_module.loads_strict_json(raw_scope))
                        subtree = self._tree(directory, self._bootstrap_values("ordinary", directory))
                        self._bootstrap_row("ordinary-directory", (), directory, subtree)
                    roots = {name: self._tree(self._scope(name), self._bootstrap_values(
                        "ordinary-directory" if name == "ordinary" else name, self._scope(name))) for name in self._NAMES}
                    return self._tree(self._ROOT, (((name,), roots[name]) for name in self._NAMES))
            finally:
                # A rejected page/group can leave a SELECT suspended. Close
                # it before dropping tables; the outer owner removes scratch.
                for cursor in tuple(self._bootstrap_cursors):
                    cursor.close()
                self._bootstrap_cursors.clear()
                self._bootstrap_scratch = None
                for name in reversed(created):
                    scratch.execute(f"DROP TABLE {name}")

    def _bootstrap_row(self, role, scope, key, value):
        encoded = canonical_json_bytes(value).decode("utf-8")
        scratch = self._bootstrap_scratch
        identity = (role, index_module._tuple_sort_key(scope), index_module._tuple_sort_key(key))
        inserted = scratch.execute("INSERT INTO occurrence_bootstrap_rows VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (*identity, canonical_json_bytes(scope).decode("utf-8"), canonical_json_bytes(key).decode("utf-8"), encoded)).rowcount
        if not inserted:
            previous = scratch.execute("SELECT value_json FROM occurrence_bootstrap_rows WHERE role=? AND scope_sort=? AND key_sort=?",
                                       identity).fetchone()
            if previous is None or previous[0] != encoded:
                raise IndexIntegrityError("experimental bootstrap physical membership collision")

    def _bootstrap_values(self, role, scope):
        for key, value in self._bootstrap_select("SELECT key_json,value_json FROM occurrence_bootstrap_rows "
                "WHERE role=? AND scope_sort=? ORDER BY key_sort", (role, index_module._tuple_sort_key(scope))):
            yield tuple(index_module.loads_strict_json(key)), index_module.loads_strict_json_object(value)

    def _bootstrap_select(self, sql, parameters=()):
        with closing(self._bootstrap_scratch.execute(sql, parameters)) as cursor:
            self._bootstrap_cursors.add(cursor)
            try:
                yield from cursor
            finally:
                self._bootstrap_cursors.discard(cursor)

    def _retained_neighbor(self, roots, identity, *, reverse=False, strict=False):
        found = self._seek(roots["occurrences"], self._scope("occurrences"), identity,
                           reverse=reverse, strict=strict)
        while found is not None and found[0][:-1] == identity[:-1]:
            self._binding(found[1], found[0], authenticate=False)
            if found[1]["retained"]:
                return found
            found = self._seek(roots["occurrences"], self._scope("occurrences"), found[0],
                               reverse=reverse, strict=True)
        return None

    def replace_source(self, root, delta):
        from research_core.owner_content_access import OwnerContentDelta

        if not isinstance(delta, OwnerContentDelta):
            raise IndexIntegrityError("experimental update requires OwnerContentDelta")
        if delta.pending_capture_projection:
            raise IndexIntegrityError("experimental update has pending Capture projection")
        removed, removals = self._source_groups((("current_at_cut", delta.removed_current),
                                                ("retained_history", delta.removed_retained)))
        added, additions = self._source_groups((("retained_history", delta.added_retained),
                                               ("current_at_cut", delta.added_current)))
        with self._operation():
            roots = self._roots(root)
            changes, affected = {}, {}
            for identity, selected in removed.keys() | added.keys():
                affected.setdefault(identity, {})[selected] = added.get((identity, selected))
            old_bindings, targets = {}, {}
            for identity, replacement in sorted(affected.items()):
                old = self._get(roots["occurrences"], self._scope("occurrences"), identity)
                old_bindings[identity] = old
                prepared = None if old is None else self._prepared_occurrence(identity, old)
                checked_fields = None

                def assert_group(group, selected, reason):
                    nonlocal checked_fields
                    flag = "current" if selected == "current_at_cut" else "retained"
                    if prepared is None or not old[flag]:
                        raise IndexIntegrityError(f"experimental {reason} is absent")
                    _directory, inventory = self._inventory_at(roots, prepared, selected)
                    if inventory._canonical_bytes() != group.inventory._canonical_bytes():
                        raise IndexIntegrityError(f"experimental {reason} qualifications differ")
                    # Same exact map/source may serve both selections. Each
                    # inventory is still authenticated, including Capture's
                    # full descriptor; only equal source-field work is reused.
                    if checked_fields is None or checked_fields != group.fields:
                        self._assert_source_fields(prepared, group.fields, selected, reason=reason)
                        checked_fields = group.fields

                flags = {}
                for selected, flag in (("current_at_cut", "current"), ("retained_history", "retained")):
                    key = identity, selected
                    if key in removed:
                        assert_group(removed[key], selected, "occurrence removal preimage")
                    elif key in added and old is not None and old[flag]:
                        assert_group(added[key], selected, "occurrence addition collision")
                    flags[flag] = (replacement[selected] is not None if selected in replacement
                                   else bool(old is not None and old[flag]))
                incoming = [group for selected, group in replacement.items() if group is not None]
                chosen = incoming[0] if incoming else None
                if chosen is not None:
                    if any(group.fields != chosen.fields or group.inventory._canonical_bytes() != chosen.inventory._canonical_bytes()
                           for group in incoming[1:]):
                        raise IndexIntegrityError("experimental current/retained occurrence qualifications differ")
                    for selected, flag in (("current_at_cut", "current"), ("retained_history", "retained")):
                        if selected not in replacement and flags[flag]:
                            assert_group(chosen, selected, "current/retained occurrence qualifications")
                else:
                    for selected, flag in (("current_at_cut", "current"), ("retained_history", "retained")):
                        if flags[flag]:
                            self._inventory_at(roots, prepared, selected)
                targets[identity] = chosen, flags
                del prepared, checked_fields
            # Every supplied preimage and surviving scope agreement is checked
            # before staging replacement bindings. No lexical Posting roundtrip
            # or retained-history scan stands between source and its field map.
            new_bindings = {}
            for identity, (chosen, flags) in sorted(targets.items()):
                old = old_bindings[identity]
                if not any(flags.values()):
                    new = None
                elif chosen is None:
                    new = {**old, **flags}
                else:
                    source_digest = self._factor({**chosen.source, "positions": [], "field_length": None})["source"]
                    facts, lengths = {}, {}
                    owner = identity[:-1]
                    for field, length, grams in index_module._field_gram_positions(chosen.fields):
                        if grams:
                            lengths[field] = length
                        for gram, absolute in grams.items():
                            index_module._validate_directory_key(("lexical", owner[0], owner[1],
                                "current_at_cut" if flags["current"] else "retained_history", owner[2], owner[3], field, gram))
                            payload = self._position_payload(absolute)
                            facts[(field, gram)] = {"positions": absolute} if payload is None else payload[0]
                        absolute = payload = None
                        del grams
                    previous = self._map_values(old, owner)
                    # Reuse an adjacent actual occurrence's owner-local map for
                    # a new revision. No revision-number arithmetic or free map.
                    anchor = old
                    if anchor is None:
                        neighbor = self._seek(roots["occurrences"], self._scope("occurrences"), identity,
                                              reverse=True, strict=True)
                        if neighbor is None or neighbor[0][:-1] != owner:
                            neighbor = self._seek(roots["occurrences"], self._scope("occurrences"), identity)
                        if neighbor is not None and neighbor[0][:-1] == owner:
                            anchor = neighbor[1]
                            self._binding(anchor, neighbor[0])
                            previous = self._map_values(anchor, owner)
                    map_root = self._tree(self._map_scope(owner), []) if anchor is None else anchor["map"]
                    delta = {key: (previous.get(key), facts.get(key)) for key in previous.keys() | facts.keys()
                             if previous.get(key) != facts.get(key)}
                    map_root = self._edit(map_root, self._map_scope(owner), delta)
                    new = {"source": source_digest, "map": map_root, "lengths": lengths, **flags}
                    del facts, previous
                new_bindings[identity] = new
                if old != new:
                    changes[identity] = (old, new)
            updated = dict(roots)
            updated["occurrences"] = self._edit(roots["occurrences"], self._scope("occurrences"), changes)
            head_changes, current_changes = {}, {}
            for owner in sorted({identity[:-1] for identity in affected}):
                old_head = self._get(roots["heads"], self._scope("heads"), owner)
                revision = None if old_head is None else old_head["revision"]
                if owner + (revision,) in new_bindings:
                    new = new_bindings[owner + (revision,)]
                    if new is None or not new["current"]:
                        revision = None
                for identity, new in new_bindings.items():
                    if identity[:-1] == owner and new is not None and new["current"]:
                        if revision is not None and revision != identity[-1]:
                            raise IndexIntegrityError("experimental owner has multiple current heads")
                        revision = identity[-1]
                head = None if revision is None else {"revision": revision}
                if head != old_head:
                    head_changes[owner] = (old_head, head)
                old_value = None if old_head is None else self._get(
                    roots["occurrences"], self._scope("occurrences"), owner + (old_head["revision"],))
                new_value = None if head is None else self._get(
                    updated["occurrences"], self._scope("occurrences"), owner + (revision,))
                old_facts, new_facts = self._map_values(old_value, owner), self._map_values(new_value, owner)
                for field, gram in old_facts.keys() ^ new_facts.keys():
                    inverse = owner[:4] + (field, gram, owner[4])
                    current_changes[inverse] = ({"present": True} if (field, gram) in old_facts else None,
                                                {"present": True} if (field, gram) in new_facts else None)
            updated["heads"] = self._edit(roots["heads"], self._scope("heads"), head_changes)
            updated["current"] = self._edit(roots["current"], self._scope("current"), current_changes)
            # Only affected occurrence boundaries and their immediate retained
            # successors can change a canonical presence event. Metadata and
            # position-only differences do not themselves create new events.
            targets = {}
            for identity in affected:
                old, new = old_bindings[identity], new_bindings[identity]
                old_facts = self._map_values(old, identity[:-1]) if old is not None and old["retained"] else {}
                new_facts = self._map_values(new, identity[:-1]) if new is not None and new["retained"] else {}
                if old_facts.keys() == new_facts.keys() and bool(old and old["retained"]) == bool(new and new["retained"]):
                    continue
                targets.setdefault(identity, set()).update(old_facts.keys() | new_facts.keys())
                successor = self._retained_neighbor(updated, identity, strict=True)
                if successor is not None:
                    targets.setdefault(successor[0], set()).update(old_facts.keys() | new_facts.keys())
            event_changes = {}
            for identity, hints in sorted(targets.items()):
                previous = self._retained_neighbor(updated, identity, reverse=True, strict=True)
                old_previous = self._retained_neighbor(roots, identity, reverse=True, strict=True)
                current = self._get(updated["occurrences"], self._scope("occurrences"), identity)
                previous_facts = self._map_values(None if previous is None else previous[1], identity[:-1])
                old_previous_facts = self._map_values(None if old_previous is None else old_previous[1], identity[:-1])
                current_facts = self._map_values(current, identity[:-1]) if current is not None and current["retained"] else {}
                # An insertion can move an ABSENCE transition earlier: a gram
                # in the old predecessor but neither the inserted occurrence
                # nor its successor leaves a now-redundant false successor
                # event. Include old boundary support, not only new presence.
                # Fixed identity makes (field, gram) the varying event-key
                # prefix. Keep every preimage/absence read, in page order.
                for field, gram in sorted(hints | old_previous_facts.keys() | previous_facts.keys() | current_facts.keys()):
                    key = identity[:4] + (field, gram, identity[4], identity[5])
                    before = self._get(roots["events"], self._scope("events"), key)
                    present = (field, gram) in current_facts
                    after = ({"present": present} if current is not None and current["retained"]
                             and present != ((field, gram) in previous_facts) else None)
                    if before != after:
                        event_changes[key] = (before, after)
            updated["events"] = self._edit(roots["events"], self._scope("events"), event_changes)
            updated["ordinary"] = super().replace_source(roots["ordinary"], removals, additions)
            delta = {(name,): (roots[name], updated[name]) for name in self._NAMES if roots[name] != updated[name]}
            result = self._edit(root, self._ROOT, delta)
            # Seal the combined graph, including an explicit caller's nested
            # update. The ordinary writer's intermediate commit stays deferred.
            return super()._commit(result)

    @staticmethod
    def _event(value):
        if not isinstance(value, dict) or set(value) != {"present"} or type(value["present"]) is not bool:
            raise IndexIntegrityError("experimental presence event shape differs")
        return value["present"]

    def _seek_lexical(self, roots, directory, bound=None, *, strict=False):
        if bound is not None and bound[0] != directory[5]:
            if bound[0] > directory[5]:
                return None
            bound = None
        prefix = self._inverse(directory)
        owner_id = "" if bound is None else bound[1]
        revision = 0 if bound is None else bound[2]
        if directory[3] == "current_at_cut":
            found = self._seek(roots["current"], self._scope("current"), prefix + (owner_id,))
            while found is not None and found[0][:-1] == prefix:
                if not self._event(found[1]):
                    raise IndexIntegrityError("experimental current membership is not positive")
                owner = prefix[:4] + (found[0][-1],)
                head = self._get(roots["heads"], self._scope("heads"), owner)
                if (head is None or set(head) != {"revision"} or not index_module._integer(head["revision"])):
                    raise IndexIntegrityError("experimental current head is absent or malformed")
                key = (owner[3], owner[4], head["revision"])
                if bound is None or (key > bound if strict else key >= bound):
                    return key
                found = self._seek(roots["current"], self._scope("current"), found[0], strict=True)
            return None
        event_key = prefix + (owner_id, revision)
        event = self._seek(roots["events"], self._scope("events"), event_key, reverse=True)
        if event is None or event[0][:-1] != event_key[:-1]:
            event = self._seek(roots["events"], self._scope("events"), event_key)
        while event is not None and event[0][:6] == prefix:
            start, state = event
            following = self._seek(roots["events"], self._scope("events"), start, strict=True)
            end = following[0][-1] if following is not None and following[0][:-1] == start[:-1] else None
            if self._event(state):
                owner = prefix[:4] + (start[-2],)
                anchor_identity = owner + (start[-1],)
                anchor = self._get(roots["occurrences"], self._scope("occurrences"), anchor_identity)
                if anchor is not None:
                    self._binding(anchor, anchor_identity, authenticate=False)
                if anchor is None or not anchor["retained"]:
                    raise IndexIntegrityError("experimental positive event occurrence is absent")
                same_owner = bound is not None and owner[4] == bound[1]
                lower = max(start[-1], bound[2]) if same_owner else start[-1]
                found = self._retained_neighbor(roots, owner + (lower,),
                    strict=bool(same_owner and strict and lower == bound[2]))
                if found is not None and (end is None or found[0][-1] < end):
                    return owner[3], owner[4], found[0][-1]
            event = following
        return None

    def _resolved_occurrence(self, roots, directory, key, *, required=False):
        owner = self._owner(directory, key)
        identity = owner + (key[2],)
        value = self._get(roots["occurrences"], self._scope("occurrences"), identity)
        flag = "current" if directory[3] == "current_at_cut" else "retained"
        if value is not None:
            self._binding(value, identity, authenticate=False)
        if value is None or not value[flag]:
            if required:
                raise IndexIntegrityError("experimental inverse points at absent occurrence")
            return None
        return SimpleNamespace(identity=identity, value=value, source=self._binding(value, identity))

    def _joined_occurrence(self, prepared, directory, key, *, required=False):
        owner = self._owner(directory, key)
        if owner + (key[2],) != prepared.identity:
            raise IndexIntegrityError("experimental prepared occurrence scope differs")
        value, source = prepared.value, prepared.source
        flag = "current" if directory[3] == "current_at_cut" else "retained"
        if not value[flag]:
            if required:
                raise IndexIntegrityError("experimental inverse points at absent occurrence")
            return None
        payload = self._get(value["map"], self._map_scope(owner), directory[6:])
        if payload is None:
            if required:
                raise IndexIntegrityError("experimental inverse disagrees with field map")
            return None
        if directory[6] not in value["lengths"]:
            raise IndexIntegrityError("experimental field lacks its occurrence length")
        length = value["lengths"][directory[6]]
        return index_module._posting_from_value(key, {**source,
            "positions": self._vector_positions(payload, directory, length), "field_length": length}, directory)

    def _joined(self, roots, directory, key, *, required=False):
        prepared = self._resolved_occurrence(roots, directory, key, required=required)
        return (None if prepared is None else
                self._joined_occurrence(prepared, directory, key, required=required))

    def posting(self, root, directory, key):
        with self._operation():
            index_module._validate_directory_key(directory)
            roots = self._roots(root)
            if directory[0] != "lexical":
                return super().posting(roots["ordinary"], directory, key)
            actual = self._seek_lexical(roots, directory, key)
            return self._joined(roots, directory, key, required=True) if actual == key else None

    def postings(self, root, directory, after=None):
        with self._operation():
            index_module._validate_directory_key(directory)
            roots = self._roots(root)
            if directory[0] != "lexical":
                yield from super().postings(roots["ordinary"], directory, after)
                return
            key = self._seek_lexical(roots, directory, after, strict=after is not None)
            while key is not None:
                yield self._joined(roots, directory, key, required=True)
                key = self._seek_lexical(roots, directory, key, strict=True)

    def search_field(self, root, prefix, query, *, after=None, origin_commit_at_most=None):
        normalized = query.casefold()
        if not normalized:
            raise ValueError("empty experimental query")
        if origin_commit_at_most is not None and not index_module._integer(origin_commit_at_most):
            raise ValueError("origin cut must be a nonnegative integer")
        width = min(3, len(normalized))
        grams = {}
        for offset in range(len(normalized) - width + 1):
            grams.setdefault(normalized[offset:offset + width], []).append(offset)
        directories = [tuple(prefix) + (gram,) for gram in grams]
        for directory in directories:
            index_module._validate_directory_key(directory)
        with self._operation():
            roots = self._roots(root)
            keys = [self._seek_lexical(roots, directory, after, strict=after is not None) for directory in directories]
            while all(key is not None for key in keys):
                largest = max(keys)
                if any(key != largest for key in keys):
                    keys = [self._seek_lexical(roots, directory, largest) if key < largest else key
                            for directory, key in zip(directories, keys)]
                    continue
                prepared = self._resolved_occurrence(roots, directories[0], largest, required=True)
                postings = [self._joined_occurrence(prepared, directory, largest, required=True) for directory in directories]
                first = postings[0]
                starts = None
                for posting, offsets in zip(postings, grams.values()):
                    if any(getattr(posting, name) != getattr(first, name) for name in (
                            *_SourceFactoredSortedDiscriminator._SOURCE_FIELDS, "field_length")):
                        raise IndexIntegrityError("experimental intersected source qualifications differ")
                    for offset in offsets:
                        shifted = {position - offset for position in posting.positions if position >= offset}
                        starts = shifted if starts is None else starts & shifted
                if starts and (origin_commit_at_most is None or first.origin_commit <= origin_commit_at_most):
                    yield first
                # Strict progress after both accepted and rejected alignments.
                keys[0] = self._seek_lexical(roots, directories[0], largest, strict=True)

    @staticmethod
    def _audit_actual_row(scratch, directory, posting):
        # Reuse the existing sorter table/order, NOT its expected-source
        # equal-key deduplication. Repeated actual membership is an error even
        # when both values happen to be equal.
        try:
            scratch.execute("INSERT INTO entries VALUES (?,?,?,?,?)", (
                index_module._tuple_sort_key(directory), index_module._tuple_sort_key(posting.key),
                canonical_json_bytes(directory).decode("utf-8"), canonical_json_bytes(posting.key).decode("utf-8"),
                posting._canonical_bytes().decode("utf-8")))
        except sqlite3.IntegrityError as exc:
            raise IndexIntegrityError("experimental duplicate actual audit membership") from exc

    def _audit_occurrences(self, root, scratch):
        """ONE complete structural traversal for both audit representations.

        Consumers validate each yielded occurrence's lexical meaning. Neither
        public adapter returns success before exhausting the inverse checks.
        Ordinary rows remain in scratch; lexical Postings are not required here.
        """
        scratch.execute("CREATE TABLE occurrence_audit (role TEXT, key_sort BLOB, key_json TEXT, value_json TEXT, "
                        "PRIMARY KEY(role,key_sort)) WITHOUT ROWID")

        def expected_row(role, key, value):
            try:
                scratch.execute("INSERT INTO occurrence_audit VALUES (?,?,?,?)", (role,
                    index_module._tuple_sort_key(key), canonical_json_bytes(key).decode("utf-8"),
                    canonical_json_bytes(value).decode("utf-8")))
            except sqlite3.IntegrityError as exc:
                raise IndexIntegrityError("experimental duplicate audit " + role) from exc

        def expected_rows(role):
            with closing(scratch.execute("SELECT key_json,value_json FROM occurrence_audit WHERE role=? ORDER BY key_sort",
                                         (role,))) as cursor:
                for key, value in cursor:
                    yield key.encode("utf-8"), value.encode("utf-8")

        def compare(role, actual):
            with closing(expected_rows(role)) as wanted, closing(actual) as observed:
                for left, right in zip_longest(wanted, observed):
                    if left != right:
                        raise IndexIntegrityError("experimental " + role + " inverse/field-map relation differs")

        roots = self._roots(root)
        with closing(super().iter_entries(roots["ordinary"])) as ordinary:
            for directory, posting in ordinary:
                if directory[0] not in {"owner_inventory", "current_field_presence"}:
                    # Otherwise a rehashed lexical fact moved out of its
                    # map/inverse could preserve source equality but hide
                    # from queries. Ordinary storage is not an escape path.
                    raise IndexIntegrityError("experimental ordinary root has a lexical membership")
                self._audit_actual_row(scratch, directory, posting)
                if directory[0] == "owner_inventory":
                    expected_row("observed_inventory", self._owner(directory, posting.key) + (posting.key[2], directory[3]), {})
        last_owner, prior_presence = None, set()
        with closing(self._items(roots["occurrences"], self._scope("occurrences"))) as occurrences:
            for identity, binding in occurrences:
                prepared = self._prepared_occurrence(identity, binding)
                owner = identity[:-1]
                if owner != last_owner:
                    last_owner, prior_presence = owner, set()
                facts, selections = prepared.facts, []
                for selected, flag in (("current_at_cut", "current"), ("retained_history", "retained")):
                    if binding[flag]:
                        expected_row("inventory", identity + (selected,), {})
                        # Ordinary traversal above already authenticated every
                        # exact typed row and rejected duplicates. Reuse only
                        # that audit-local row, not another tree point read or
                        # a writer/expected-source value. Public/update reads
                        # still use _inventory_at and authenticate their roots.
                        directory = ("owner_inventory", owner[0], owner[1], selected, owner[2], owner[3])
                        key = (owner[3], owner[4], identity[-1])
                        inventory = scratch.execute("SELECT value_json FROM entries WHERE directory_sort=? AND posting_sort=?",
                            (index_module._tuple_sort_key(directory), index_module._tuple_sort_key(key))).fetchone()
                        if inventory is None:
                            raise IndexIntegrityError("experimental occurrence inventory is absent")
                        value = index_module.loads_strict_json_object(inventory[0])
                        if not _SourceFactoredSortedDiscriminator._same_json(
                                self._source_value(value, inventory=True), prepared.source):
                            raise IndexIntegrityError("experimental source group mixes qualifications")
                        del value, inventory
                        selections.append(selected)
                yield prepared, tuple(selections)
                if binding["current"]:
                    expected_row("heads", owner, {"revision": identity[-1]})
                    for field, gram in facts:
                        expected_row("current", owner[:4] + (field, gram, owner[4]), {"present": True})
                if binding["retained"]:
                    for field, gram in prior_presence ^ facts.keys():
                        expected_row("events", owner[:4] + (field, gram, owner[4], identity[-1]),
                                     {"present": (field, gram) in facts})
                    prior_presence = set(facts)
                # No previous map's bodies survive into the next source
                # outside the existing bounded operation cache.
                del prepared, facts
        compare("inventory", expected_rows("observed_inventory"))
        for name in ("heads", "current", "events"):
            with closing(self._items(roots[name], self._scope(name))) as actual:
                # Canonical bytes distinguish 1/true in keys AND values;
                # dictionary/Python equality cannot provide that check.
                compare(name, ((canonical_json_bytes(key), canonical_json_bytes(value)) for key, value in actual))

    def iter_entries(self, root):
        # Preserve the complete logical iterator for its existing consumers.
        # All internal relations are checked before the first outward row.
        with self._operation(), index_module._SortedEntries((), integrity_error=IndexIntegrityError) as ordered:
            scratch = ordered._database()
            with closing(self._audit_occurrences(root, scratch)) as occurrences:
                for prepared, selections in occurrences:
                    for directory, posting in self._logical_scopes(prepared, selections):
                        self._audit_actual_row(scratch, directory, posting)
                    del prepared
            with closing(ordered.iter_entries()) as actual:
                yield from actual

    def audit_sources(self, root, inventory, components=None):
        """Compare fresh SOURCE meaning, without expanding lexical Postings.

        Scratch holds qualified source text/descriptors, not an all-history
        Python inventory. One actual map, one expected field's grams and the
        existing bounded LRU remain materialized. Sources are authenticated by
        the caller; synthetic fixture cuts gain no Store custody claim here.
        """
        from research_core.owner_content_access import source_descriptor_entries

        started = time.perf_counter()
        with self._operation(), index_module._SortedEntries((), integrity_error=IndexIntegrityError) as ordered:
            scratch = ordered._database()
            scratch.execute("CREATE TABLE source_audit_expected (identity_sort BLOB PRIMARY KEY, source_json TEXT, "
                            "fields_json TEXT, inventory_json TEXT, is_current INTEGER, is_retained INTEGER, seen INTEGER) WITHOUT ROWID")
            scratch.execute("CREATE TABLE source_audit_ordinary (directory_sort BLOB, posting_sort BLOB, value_json TEXT, "
                            "PRIMARY KEY(directory_sort,posting_sort)) WITHOUT ROWID")
            for selected, source in inventory:
                for directory, posting in source_descriptor_entries(source, selected):
                    key = (index_module._tuple_sort_key(directory), index_module._tuple_sort_key(posting.key))
                    encoded = posting._canonical_bytes().decode("utf-8")
                    previous = scratch.execute("SELECT value_json FROM source_audit_ordinary "
                                               "WHERE directory_sort=? AND posting_sort=?", key).fetchone()
                    if previous is None:
                        scratch.execute("INSERT INTO source_audit_ordinary VALUES (?,?,?)", (*key, encoded))
                    elif previous[0] != encoded:
                        raise IndexIntegrityError("experimental source audit has conflicting descriptor membership")
                    if directory[0] != "owner_inventory":
                        continue  # Presence is once per source, NOT per variant.
                    identity = self._owner(directory, posting.key) + (posting.key[2],)
                    identity_sort = index_module._tuple_sort_key(identity)
                    source_json = canonical_json_bytes(self._source_value(posting.to_mapping(), inventory=True)).decode("utf-8")
                    # Casefolded text is a lossless normalization for this
                    # lexical relation; raw case differences were never keys.
                    fields_json = canonical_json_bytes({name: text.casefold()
                        for name, text in source.fields[directory[4]].items()}).decode("utf-8")
                    flags = (int(selected == "current_at_cut"), int(selected == "retained_history"))
                    previous = scratch.execute("SELECT source_json,fields_json,inventory_json FROM source_audit_expected WHERE identity_sort=?",
                                               (identity_sort,)).fetchone()
                    if previous is None:
                        scratch.execute("INSERT INTO source_audit_expected VALUES (?,?,?,?,?,?,0)",
                                        (identity_sort, source_json, fields_json, encoded, *flags))
                    elif previous != (source_json, fields_json, encoded):
                        raise IndexIntegrityError("experimental source audit occurrence qualifications differ")
                    else:
                        scratch.execute("UPDATE source_audit_expected SET is_current=MAX(is_current,?),is_retained=MAX(is_retained,?) "
                                        "WHERE identity_sort=?", (*flags, identity_sort))
            prepared_at = time.perf_counter()
            count = 0
            with closing(self._audit_occurrences(root, scratch)) as occurrences:
                for prepared, selections in occurrences:
                    identity, binding = prepared.identity, prepared.value
                    identity_sort = index_module._tuple_sort_key(identity)
                    expected = scratch.execute("SELECT source_json,fields_json,is_current,is_retained,seen "
                        "FROM source_audit_expected WHERE identity_sort=?", (identity_sort,)).fetchone()
                    if expected is None or expected[4]:
                        raise IndexIntegrityError("experimental source audit has an extra or repeated occurrence")
                    source_json, fields_json, current, retained, _seen = expected
                    if (canonical_json_bytes(prepared.source).decode("utf-8") != source_json
                            or (int(binding["current"]), int(binding["retained"])) != (current, retained)):
                        raise IndexIntegrityError("experimental source audit occurrence qualifications differ")
                    fields = index_module.loads_strict_json_object(fields_json)
                    lexical_count = self._assert_source_fields(prepared, fields, selections[0])
                    count += lexical_count * len(selections)
                    scratch.execute("UPDATE source_audit_expected SET seen=1 WHERE identity_sort=?", (identity_sort,))
                    del prepared, fields
            if scratch.execute("SELECT 1 FROM source_audit_expected WHERE seen=0 LIMIT 1").fetchone() is not None:
                raise IndexIntegrityError("experimental source audit omitted an eligible occurrence")
            with closing(scratch.execute("SELECT directory_sort,posting_sort,value_json FROM source_audit_ordinary "
                                         "ORDER BY directory_sort,posting_sort")) as expected:
                with closing(scratch.execute("SELECT directory_sort,posting_sort,value_json FROM entries "
                                             "ORDER BY directory_sort,posting_sort")) as actual:
                    for wanted, observed in zip_longest(expected, actual):
                        if wanted != observed:
                            raise IndexIntegrityError("experimental source audit ordinary relation differs")
                        count += 1
            compared_at = time.perf_counter()
        if components is not None:
            components.update(source_derivation_and_sort_seconds=prepared_at - started,
                ordered_source_graph_comparison_seconds=compared_at - prepared_at,
                scratch_cleanup_seconds=time.perf_counter() - compared_at)
        return count


class _LayoutSearchDiscriminator:
    """Reuse the production positional algorithm over test-only layout reads.

    This is not a public search/cursor implementation. Candidate query work
    reuses the existing bounded cache for one generator/page, never across
    pages. The whole-manifest control and stored representations are unchanged.
    """

    def __init__(self, layout, root):
        self.layout, self.root_digest = layout, root

    @staticmethod
    def _fail(message):
        raise IndexIntegrityError(message)

    def _lookup(self, root, kind, scope, directory):
        if kind != "directory" or scope != () or root != self.root_digest:
            self._fail("experimental query requested an unsupported tree")
        index_module._validate_directory_key(directory)
        if isinstance(self.layout, _MultiwayRangeDiscriminator):
            subtree = self.layout._get(root, (), directory)
        else:
            subtree = next((item for item in self.layout._manifest(root)["directories"]
                            if tuple(item["key"]) == directory), None)
        return None if subtree is None else SimpleNamespace(value={
            "root_digest": subtree, "entry_count": subtree["count"],
        })

    def _checked(self, subtree, kind, directory):
        if kind != "posting":
            self._fail("experimental query requested an unsupported commitment")
        if isinstance(self.layout, _MultiwayRangeDiscriminator):
            self.layout._posting_count(subtree, directory)
        elif tuple(subtree["key"]) != directory:
            self._fail("experimental packed query scope differs")
        # The packed manifest authenticates leaf summaries; the selected leaf
        # bodies are authenticated by postings/posting, exactly as before.
        return SimpleNamespace(count=subtree["count"])

    def postings(self, directory, *, after=None):
        return self.layout.postings(self.root_digest, directory, after)

    def posting(self, directory, key):
        return self.layout.posting(self.root_digest, directory, key)

    def search_field(self, prefix, query, *, after=None, origin_commit_at_most=None):
        if isinstance(self.layout, _OccurrenceRangeDiscriminator):
            if self.layout._depth:
                self._fail("experimental query cannot share an active operation")
            with closing(self.layout.search_field(self.root_digest, prefix, query, after=after,
                                                 origin_commit_at_most=origin_commit_at_most)) as iterator:
                yield from iterator
            return
        candidate = isinstance(self.layout, _MultiwayRangeDiscriminator)
        if candidate and self.layout._depth:
            self._fail("experimental query cannot share an active operation")
        operation = self.layout._operation() if candidate else nullcontext()
        iterator = index_module.OwnerContentIndex.search_field(
            self, prefix, query, after=after, origin_commit_at_most=origin_commit_at_most,
        )
        with operation, closing(iterator):
            yield from iterator

    def page(self, prefix, query, limit, *, after=None, origin_commit_at_most=None):
        # The production page helper intentionally reads one lookahead item.
        # Explicit close releases its unfinished generator before the next page
        # request, including validation errors and exceptions during traversal.
        with closing(self.search_field(prefix, query, after=after,
                                       origin_commit_at_most=origin_commit_at_most)) as iterator:
            return index_module.OwnerContentIndex.page(iterator, limit)


def _layout_totals(connection):
    return connection.execute(
        "SELECT COUNT(*),COALESCE(SUM(length(CAST(body AS BLOB))),0) FROM packed_posting_experiment"
    ).fetchone()


def _layout_categories(connection):
    result = {}
    for category, count, size in connection.execute(
        "SELECT CASE WHEN node.kind IN ('source','range-source') THEN 'source' "
        "WHEN node.kind='range-position-vector' THEN 'vector' "
        "WHEN json_extract(node.body,'$.scope[0]')='overflow' THEN 'overflow' "
        "WHEN node.kind='manifest' OR json_extract(node.body,'$.scope')='[]' "
        "THEN 'directory' ELSE 'posting' END,"
        "COUNT(*),SUM(length(CAST(node.body AS BLOB))) FROM packed_posting_experiment AS node GROUP BY 1"
    ):
        result[category] = (count, size)
    return result


def _measure_layout(testcase, packed, ranges, action, *, classify=False):
    """Shared small-fixture counters; no production route or resource claim."""
    connection = packed.connection
    old_count, old_bytes = _layout_totals(connection)
    old_categories = _layout_categories(connection) if classify else {}
    metrics = {"hash_calls": 0, "hash_bytes": 0, "object_loads": 0, "object_selects": 0}
    original_hash, original_load = hashlib.sha256, packed._load_record
    original_json, original_native_json = canonical_json_bytes, _native_json_bytes
    # Both local encoders count; production Posting/source serializers do not.
    # Time includes the encoder call only; the enclosing elapsed time also
    # includes this optional counter's clock/call overhead, not just its work.
    helper_json = {"calls": 0, "utf8_bytes": 0, "elapsed_seconds": 0.0}
    original_store, original_write = packed._store, ranges._write
    auth_categories = ("page_auth", "source_auth", "vector_auth")
    attribution = {
        name: {"loads": 0, "unique_objects": 0, "repeated_loads": 0, "hash_calls": 0, "hash_bytes": 0}
        for name in auth_categories
    }
    attribution.update(
        object_encode={"hash_calls": 0, "hash_bytes": 0, "unique_digests": 0, "repeated_hashes": 0},
        other={"hash_calls": 0, "hash_bytes": 0},
    )
    seen = {name: set() for name in (*auth_categories, "object_encode")}
    hash_context = ["other"]

    def counted_json(encoder, value):
        helper_json["calls"] += 1
        started = time.perf_counter()
        try:
            raw = encoder(value)
        finally:
            helper_json["elapsed_seconds"] += time.perf_counter() - started
        helper_json["utf8_bytes"] += len(raw)
        return raw

    def json_bytes(value):
        return counted_json(original_json, value)

    def native_json_bytes(value):
        return counted_json(original_native_json, value)

    def digest(raw=b"", **kwargs):
        metrics["hash_calls"] += 1
        metrics["hash_bytes"] += len(raw)
        category = hash_context[-1]
        counts = attribution[category]
        counts["hash_calls"] += 1
        counts["hash_bytes"] += len(raw)
        result = original_hash(raw, **kwargs)
        if category == "object_encode":
            identity = result.hexdigest()
            counts["repeated_hashes" if identity in seen[category] else "unique_digests"] += 1
            seen[category].add(identity)
        return result

    def load(identity, kind):
        metrics["object_loads"] += 1
        category = ("source_auth" if kind in {"source", "range-source"}
                    else "vector_auth" if kind == "range-position-vector" else "page_auth")
        counts = attribution[category]
        counts["loads"] += 1
        counts["repeated_loads" if identity in seen[category] else "unique_objects"] += 1
        seen[category].add(identity)
        hash_context.append(category)
        try:
            return original_load(identity, kind)
        finally:
            hash_context.pop()

    def encode(method, *args, **kwargs):
        hash_context.append("object_encode")
        try:
            return method(*args, **kwargs)
        finally:
            hash_context.pop()

    def store(*args, **kwargs):
        return encode(original_store, *args, **kwargs)

    def write(*args, **kwargs):
        return encode(original_write, *args, **kwargs)

    def statement(sql):
        if sql.upper().startswith("SELECT") and "packed_posting_experiment" in sql:
            metrics["object_selects"] += 1

    connection.set_trace_callback(statement)
    try:
        with (mock.patch.object(hashlib, "sha256", new=digest),
              mock.patch.object(packed, "_load_record", new=load),
              mock.patch.object(sys.modules[__name__], "canonical_json_bytes", new=json_bytes),
              mock.patch.object(sys.modules[__name__], "_native_json_bytes", new=native_json_bytes),
              mock.patch.object(packed, "_store", new=store),
              mock.patch.object(ranges, "_write", new=write)):
            started = time.perf_counter()
            result = action()
            metrics["elapsed_seconds"] = time.perf_counter() - started
    finally:
        connection.set_trace_callback(None)
    new_count, new_bytes = _layout_totals(connection)
    metrics.update(new_objects=new_count - old_count, new_encoded_bytes=new_bytes - old_bytes)
    testcase.assertEqual(sum(item["hash_calls"] for item in attribution.values()), metrics["hash_calls"])
    testcase.assertEqual(sum(item["hash_bytes"] for item in attribution.values()), metrics["hash_bytes"])
    testcase.assertEqual(sum(attribution[name]["loads"] for name in auth_categories),
                     metrics["object_loads"])
    for name in auth_categories:
        counts = attribution[name]
        testcase.assertEqual(counts["loads"], counts["unique_objects"] + counts["repeated_loads"])
    encoded = attribution["object_encode"]
    testcase.assertEqual(encoded["hash_calls"], encoded["unique_digests"] + encoded["repeated_hashes"])
    metrics["attribution"] = attribution
    metrics["helper_canonical_json"] = helper_json
    if classify:
        new_categories = _layout_categories(connection)
        categories = ("source", "directory", "posting", "overflow", "vector")
        for category in categories:
            old, new = old_categories.get(category, (0, 0)), new_categories.get(category, (0, 0))
            metrics[category + "_new_objects"] = new[0] - old[0]
            metrics[category + "_new_encoded_bytes"] = new[1] - old[1]
        testcase.assertEqual(sum(metrics[name + "_new_objects"] for name in categories), metrics["new_objects"])
        testcase.assertEqual(sum(metrics[name + "_new_encoded_bytes"] for name in categories), metrics["new_encoded_bytes"])
    return result, metrics


class OwnerContentIndexTests(unittest.TestCase):
    """Private access-graph checks, not Store publication or source-custody proof."""

    def _occurrence_audit_oracles(self, experiment, root, source_entries, inventory):
        connection = experiment.packed.connection

        def audit_read_only(selected_root, *, error=None, early_close=False, sources=None, source_only=False):
            for source_shaped in ((True,) if source_only else (False, True)):
                opened, original_enter = [], index_module._SortedEntries.__enter__

                def record_open(sorter):
                    result = original_enter(sorter)
                    opened.append((sorter, Path(sorter._directory.name)))
                    return result

                def run():
                    if source_shaped:
                        return experiment.audit_sources(selected_root, inventory if sources is None else sources)
                    return tuple(experiment.iter_entries(selected_root))

                before = connection.total_changes
                with mock.patch.object(index_module._SortedEntries, "__enter__", new=record_open):
                    if error is not None:
                        with self.assertRaisesRegex((ValueError, RuntimeError), error):
                            run()
                    elif early_close and not source_shaped:
                        iterator = experiment.iter_entries(selected_root)
                        self.assertIsNotNone(next(iterator))
                        self.assertEqual(len(opened), 1)
                        self.assertTrue(opened[0][1].exists())
                        iterator.close()
                    else:
                        result = run()
                        if source_shaped:
                            self.assertEqual(result, len(source_entries))
                self.assertEqual(connection.total_changes, before)
                self.assertEqual(len(opened), 1)
                for sorter, path in opened:
                    self.assertIsNone(sorter._connection)
                    self.assertIsNone(sorter._directory)
                    self.assertFalse(path.exists())
                self.assertEqual((experiment._depth, experiment._cache, experiment._pending), (0, {}, {}))

        lexical = next(entry for entry in source_entries
            if entry[0][0] == "lexical" and entry[0][3:5] == ("current_at_cut", "root")
            and entry[0][6:] == ("content", " c"))
        directory, posting = lexical
        owner = experiment._owner(directory, posting.key)
        identity = owner + (posting.key[2],)
        moved = tuple(entry for entry in source_entries
                      if entry[0][0] == "lexical" and entry[0][4:] == directory[4:] and entry[1].key == posting.key)
        self.assertEqual(len(moved), 2)  # Current and retained exact qualifications.
        for substitute in (False, True):
            connection.execute("SAVEPOINT audit_ordinary_fault")
            try:
                with experiment._operation():
                    roots = experiment._roots(root)
                    ordinary = _MultiwayRangeDiscriminator.replace_source(experiment, roots["ordinary"], (), moved)
                    changes = {("ordinary",): (roots["ordinary"], ordinary)}
                    if substitute:
                        binding = experiment._get(roots["occurrences"], experiment._scope("occurrences"), identity)
                        field_key = directory[6:]
                        before = experiment._get(binding["map"], experiment._map_scope(owner), field_key)
                        self.assertIsNotNone(before)
                        altered_map = experiment._edit(binding["map"], experiment._map_scope(owner), {field_key: (before, None)})
                        altered_binding = {**binding, "map": altered_map}
                        occurrences = experiment._edit(roots["occurrences"], experiment._scope("occurrences"),
                                                       {identity: (binding, altered_binding)})
                        changes[("occurrences",)] = (roots["occurrences"], occurrences)
                        inverse = owner[:4] + field_key + (owner[4],)
                        for name, key in (("current", inverse), ("events", inverse + (identity[-1],))):
                            self.assertEqual(experiment._get(roots[name], experiment._scope(name), key), {"present": True})
                            altered = experiment._edit(roots[name], experiment._scope(name), {key: ({"present": True}, None)})
                            changes[(name,)] = (roots[name], altered)
                    broken = experiment._commit(experiment._edit(root, experiment._ROOT, changes))
                if substitute:
                    # Show the actual escape: the full reconstructed logical
                    # relation still equals source, although this namespace
                    # movement defeats the query inverse. This small fault
                    # oracle intentionally materializes only its tiny fixture.
                    with experiment._operation():
                        broken_roots = experiment._roots(broken)
                        raw_relation = list(_MultiwayRangeDiscriminator.iter_entries(experiment, broken_roots["ordinary"]))
                        for key, value in experiment._items(broken_roots["occurrences"], experiment._scope("occurrences")):
                            prepared = experiment._prepared_occurrence(key, value)
                            selections = [scope for scope, flag in (("current_at_cut", "current"), ("retained_history", "retained")) if value[flag]]
                            raw_relation.extend(experiment._logical_scopes(prepared, selections))
                    canonical = lambda entries: sorted((scope, item.key, item._canonical_bytes()) for scope, item in entries)
                    self.assertEqual(canonical(raw_relation), canonical(source_entries))
                audit_read_only(broken, error="ordinary root has a lexical")
            finally:
                connection.execute("ROLLBACK TO audit_ordinary_fault")
                connection.execute("RELEASE audit_ordinary_fault")

        # Equal actual rows cannot disappear through expected-source dedup.
        before = connection.total_changes
        with index_module._SortedEntries((), integrity_error=IndexIntegrityError) as actual:
            experiment._audit_actual_row(actual._database(), *lexical)
            with self.assertRaisesRegex(IndexIntegrityError, "duplicate actual audit"):
                experiment._audit_actual_row(actual._database(), *lexical)
        self.assertEqual(connection.total_changes, before)
        connection.execute("SAVEPOINT audit_scalar_fault")
        try:
            with experiment._operation():
                roots = experiment._roots(root)
                key = owner[:4] + directory[6:] + (owner[4],)
                # Deliberately rehash the malformed body, rather than asking
                # the valid mutation path to author a non-Boolean membership.
                changed = experiment._tree(experiment._scope("current"),
                    ((found, {"present": 1} if found == key else value)
                     for found, value in experiment._items(roots["current"], experiment._scope("current"))))
                broken = experiment._commit(experiment._edit(root, experiment._ROOT, {("current",): (roots["current"], changed)}))
            audit_read_only(broken, error="current inverse/field-map")
        finally:
            connection.execute("ROLLBACK TO audit_scalar_fault")
            connection.execute("RELEASE audit_scalar_fault")
        with mock.patch.object(experiment, "_inventory_at", side_effect=AssertionError("audit repeated inventory tree read")):
            audit_read_only(root, early_close=True)
        original_occurrences = experiment._audit_occurrences

        def interrupted_occurrences(*args):
            with closing(original_occurrences(*args)) as rows:
                yield next(rows)
                raise RuntimeError("injected audit reconstruction failure")

        with mock.patch.object(experiment, "_audit_occurrences", new=interrupted_occurrences):
            audit_read_only(root, error="audit reconstruction failure")

        # Fresh expectations come from SOURCE, never the stored map or a
        # builder-prepared digest. Exact duplicate source input may coalesce;
        # missing, extra, conflicting and same-digest/different-text input may not.
        audit_read_only(root, sources=inventory + inventory, source_only=True)
        audit_read_only(root, sources=inventory[:-1], source_only=True, error="source audit")
        selected_source = inventory[0][1]
        extra_source = replace(selected_source, identity="context.occurrence.absent")
        audit_read_only(root, sources=inventory + (("retained_history", extra_source),),
                        source_only=True, error="omitted an eligible occurrence")
        for changed_source in (
                replace(selected_source, selected_at_commit=99),
                replace(selected_source, fields={variant: {**fields, "content": "xb c"}
                    for variant, fields in selected_source.fields.items()})):
            changed_inventory = tuple((scope, changed_source if item == selected_source else item)
                                      for scope, item in inventory)
            audit_read_only(root, sources=changed_inventory, source_only=True, error="source audit")
        conflicting = inventory + (("retained_history", replace(selected_source, selected_at_commit=99)),)
        audit_read_only(root, sources=conflicting, source_only=True, error="conflicting|qualifications")

        original_row, original_grams = experiment._audit_actual_row, index_module._field_gram_positions
        derivations = []

        def nonlexical_row(scratch, directory, posting):
            self.assertNotEqual(directory[0], "lexical")
            return original_row(scratch, directory, posting)

        def counted_grams(fields):
            derivations.append(1)
            yield from original_grams(fields)

        with (mock.patch.object(experiment, "_logical_scopes", side_effect=AssertionError("expanded lexical audit")),
              mock.patch.object(experiment, "_audit_actual_row", new=nonlexical_row),
              mock.patch.object(index_module, "_field_gram_positions", new=counted_grams)):
            audit_read_only(root, source_only=True)
        self.assertEqual(len(derivations), len({(item.project_id, item.mission_id, variant,
            item.kind, item.identity, item.revision) for _scope, item in inventory for variant in item.fields}))

        # Rehashed malformed positions include True at the otherwise valid
        # integer position 1; Python equality alone would incorrectly pass it.
        for malformed in ({"positions": [True]}, {"positions": [1, 1]}, {"positions": [4]},
                          {"first": 1, "count": 2, "gaps": [[0, 1]]}):
            connection.execute("SAVEPOINT audit_position_fault")
            try:
                with experiment._operation():
                    roots = experiment._roots(root)
                    binding = experiment._get(roots["occurrences"], experiment._scope("occurrences"), identity)
                    field_key = ("content", "b")
                    before = experiment._get(binding["map"], experiment._map_scope(owner), field_key)
                    self.assertEqual(experiment._vector_positions(before, directory[:6] + field_key, 4), [1])
                    # The valid writer's Python-equality no-op shortcut treats
                    # [True] as [1]. Forge/re-hash the malformed body directly,
                    # as the present:1 oracle above does, then prove its bytes.
                    altered_map = experiment._tree(experiment._map_scope(owner),
                        ((found, malformed if found == field_key else value)
                         for found, value in experiment._items(binding["map"], experiment._map_scope(owner))))
                    self.assertNotEqual(altered_map["digest"], binding["map"]["digest"])
                    self.assertEqual(canonical_json_bytes(experiment._get(altered_map, experiment._map_scope(owner), field_key)),
                                     canonical_json_bytes(malformed))
                    altered = experiment._edit(roots["occurrences"], experiment._scope("occurrences"),
                                              {identity: (binding, {**binding, "map": altered_map})})
                    broken = experiment._commit(experiment._edit(root, experiment._ROOT,
                        {("occurrences",): (roots["occurrences"], altered)}))
                audit_read_only(broken, error="position|invalid|bound")
            finally:
                connection.execute("ROLLBACK TO audit_position_fault")
                connection.execute("RELEASE audit_position_fault")

        for fault in ("inventory", "inventory_qualification", "source", "scope"):
            connection.execute("SAVEPOINT audit_qualification_fault")
            try:
                with experiment._operation():
                    roots = experiment._roots(root)
                    binding = experiment._get(roots["occurrences"], experiment._scope("occurrences"), identity)
                    if fault in {"inventory", "inventory_qualification"}:
                        inventory_directory = ("owner_inventory", *owner[:2], "current_at_cut", *owner[2:4])
                        inventory_posting = _MultiwayRangeDiscriminator.posting(
                            experiment, roots["ordinary"], inventory_directory, posting.key)
                        self.assertIsNotNone(inventory_posting)
                        additions = () if fault == "inventory" else ((inventory_directory,
                            replace(inventory_posting, metadata={**inventory_posting.metadata, "selected_at_commit": 999})),)
                        altered = _MultiwayRangeDiscriminator.replace_source(experiment, roots["ordinary"],
                            ((inventory_directory, inventory_posting),), additions)
                        change = {("ordinary",): (roots["ordinary"], altered)}
                    else:
                        if fault == "source":
                            malformed_source = {**experiment._binding(binding, identity), "source_origin_commit": True}
                            source_digest = experiment._factor({**malformed_source, "positions": [], "field_length": None})["source"]
                            altered_binding = {**binding, "source": source_digest}
                        else:
                            altered_binding = {**binding, "current": 1}
                        if fault == "scope":
                            # True == 1 must not turn this malformed read-side
                            # fixture into an unchanged valid writer result.
                            altered = experiment._tree(experiment._scope("occurrences"),
                                ((found, altered_binding if found == identity else value)
                                 for found, value in experiment._items(roots["occurrences"], experiment._scope("occurrences"))))
                        else:
                            altered = experiment._edit(roots["occurrences"], experiment._scope("occurrences"),
                                                      {identity: (binding, altered_binding)})
                        self.assertNotEqual(altered["digest"], roots["occurrences"]["digest"])
                        self.assertEqual(canonical_json_bytes(experiment._get(altered, experiment._scope("occurrences"), identity)),
                                         canonical_json_bytes(altered_binding))
                        change = {("occurrences",): (roots["occurrences"], altered)}
                    broken = experiment._commit(experiment._edit(root, experiment._ROOT, change))
                audit_read_only(broken, error="inventory|qualifications|binding")
            finally:
                connection.execute("ROLLBACK TO audit_qualification_fault")
                connection.execute("RELEASE audit_qualification_fault")
        return {"ordinary_duplicate_rejected": 1, "ordinary_substitution_rejected": 1,
                "equal_actual_duplicate_rejected": 1, "canonical_scalar_types_verified": 1,
                "early_close_and_error_cleanup_verified": 1, "target_read_only_verified": 1,
                "source_inventory_and_qualifications_verified": 1, "strict_source_positions_verified": 1,
                "source_audit_avoids_lexical_posting_expansion": 1, "source_derivations_per_occurrence": len(derivations),
                "audit_inventory_scratch_reuse_verified": 1}

    def _native_json_guards(self):
        """Native encoding preserves bytes; provenance never broadens its input."""
        texts = ('null', 'true', 'false', '0', '-0.0', '1.25', '1e-100',
                 '1208925819614629174706193', '""', '[]', '{}',
                 r'"Stra\u00dfe \u0130 \u03a3 \ud83d\ude00 \u0000 \\ \""',
                 '{"z":[true,1,null,-0.0],"a":{"nested":[],"text":"Σ"}}')
        for text in texts:
            value = index_module.loads_strict_json(text)
            self.assertEqual(_native_json_bytes(value), canonical_json_bytes(value))
        self.assertNotEqual(_native_json_bytes({"present": True}), _native_json_bytes({"present": 1}))
        for raw in ('{"duplicate":1,"duplicate":2}', '{"nested":{"a":0,"a":1}}',
                    '{"value":NaN}', '{"value":Infinity}', '{"value":-Infinity}'):
            with self.assertRaises(ValueError):
                index_module.loads_strict_json_object(raw)
        for value in (float("inf"), float("-inf"), float("nan"),
                      index_module.loads_strict_json('1e999')):
            for encoder in (canonical_json_bytes, _native_json_bytes):
                with self.assertRaises(ValueError):
                    encoder(value)
        surrogate = index_module.loads_strict_json(r'"\ud800"')
        for encoder in (canonical_json_bytes, _native_json_bytes):
            with self.assertRaises(UnicodeEncodeError):
                encoder(surrogate)

        domain = MappingProxyType({True: MappingProxyType({"sequence": ("Σ", 2 ** 80)})})
        with self.assertRaises(TypeError):
            _native_json_bytes(domain)
        # A builtin dict alone is NOT sufficient provenance: domain key
        # normalization spells True as "True", whereas JSON spells it "true".
        self.assertNotEqual(_native_json_bytes({True: 1}), canonical_json_bytes({True: 1}))
        with closing(sqlite3.connect(":memory:")) as connection:
            packed = _PackedPostingDiscriminator(connection)
            for compact in (False, True):
                engine = _MultiwayRangeDiscriminator(packed, compact_page_keys=compact)
                scope = engine._OVERFLOW
                with engine._operation():
                    root = engine._tree(scope, [(("native-provenance", 1), {"chunk": domain})])
                    with mock.patch(__name__ + "._native_json_bytes",
                            side_effect=AssertionError("pending domain body entered native encoder")):
                        pending = engine._node(root, scope, children=False)
                        self.assertFalse(engine._object(root["digest"], root["kind"]).native_json)
                        engine._commit(root)
                    expected = canonical_json_bytes(pending)
                with engine._operation(), mock.patch(__name__ + ".canonical_json_bytes",
                        side_effect=AssertionError("strict decoded body was domain-normalized")):
                    observed = engine._node(root, scope, children=False)
                    self.assertTrue(engine._object(root["digest"], root["kind"]).native_json)
                    self.assertEqual(_native_json_bytes(observed), expected)

            value = {"qualification": "Straße Σ", "count": 2 ** 80, "present": True}
            wanted = canonical_json_bytes(value)
            observed, measured = _measure_layout(self, packed, engine,
                lambda: (canonical_json_bytes(value), _native_json_bytes(value)))
            self.assertEqual(observed, (wanted, wanted))
            self.assertEqual(measured["helper_canonical_json"]["calls"], 2)
            self.assertEqual(measured["helper_canonical_json"]["utf8_bytes"], 2 * len(wanted))
            self.assertGreaterEqual(measured["helper_canonical_json"]["elapsed_seconds"], 0)

            digest = packed._store("native-guard", value=value)
            body, extent = packed._load_record(digest, "native-guard")
            raw = canonical_json_bytes(body)
            self.assertEqual(extent, len(raw))
            self.assertEqual(_native_json_bytes(body), raw)
            malformed = [json.dumps(body, ensure_ascii=False, indent=2),
                         '{"duplicate":1,"duplicate":2}', '{"value":NaN}', '{"value":1e999}']
            malformed.extend(canonical_json_bytes({**body, name: changed}).decode("utf-8")
                             for name, changed in (("domain", "wrong-domain"),
                                                   ("profile", "0" * 64), ("kind", "wrong-kind")))
            for text in malformed:
                changed_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                connection.execute("INSERT OR REPLACE INTO packed_posting_experiment VALUES (?,?,?)",
                                   (changed_digest, "native-guard", text))
                with self.assertRaises(ValueError):
                    packed._load_record(changed_digest, "native-guard")
            connection.execute("INSERT INTO packed_posting_experiment VALUES (?,?,?)",
                               ("f" * 64, "native-guard", raw.decode("utf-8")))
            with self.assertRaises(IndexIntegrityError):
                packed._load_record("f" * 64, "native-guard")

    def _compact_page_guards(self):
        """Bounded codec equivalence/fault cases; no new query or tree engine."""
        from research_core.owner_content_access import OwnerContentDelta, SourceProjection, source_entries

        with closing(sqlite3.connect(":memory:")) as connection:
            packed = _PackedPostingDiscriminator(connection)
            plain = _MultiwayRangeDiscriminator(packed, page_bytes=1024)
            compact = _MultiwayRangeDiscriminator(packed, page_bytes=1024, compact_page_keys=True)
            scope = compact._OVERFLOW  # Generic value leaves need no source links.
            keys = [(), ("a",), ("a", ""), ("a", "Straße", 2), ("a", "İ", 0),
                    ("a", "İ", 2 ** 80 + 17), ("a\0", "Σ", 1)]
            keys += [(PROJECT, MISSION, "root", "capture", "content", "abc",
                      "raw-capture:" + f"{ordinal:048x}", ordinal * 7) for ordinal in range(96)]
            values = [(key, {"chunk": "x" * 32, "ordinal": ordinal}) for ordinal, key in enumerate(sorted(keys))]

            def make(engine, entries):
                with engine._operation():
                    return engine._commit(engine._tree(scope, entries))

            def relation(engine, root):
                with engine._operation():
                    return list(engine._items(root, scope))

            retained = []
            for entries in ([], values[:1], values):
                control, result = make(plain, entries), make(compact, entries)
                self.assertEqual(relation(compact, result), relation(plain, control))
                retained.append((result, entries))
            root = retained[-1][0]
            self.assertGreaterEqual(root["height"], 2)
            with compact._operation():
                unchanged = compact._commit(compact._finish(scope, compact._update(root, scope,
                    {values[10][0]: (values[10][1], values[10][1])})))
            self.assertEqual(unchanged, root)
            before = _layout_totals(connection)
            with compact._operation(), self.assertRaisesRegex(IndexIntegrityError, "preimage"):
                compact._update(root, scope, {values[10][0]: ({"chunk": "wrong"}, None)})
            self.assertEqual(_layout_totals(connection), before)
            with compact._operation():
                sparse = compact._commit(compact._finish(scope, compact._update(root, scope,
                    {key: (value, None) for key, value in values[1:]})))
            self.assertEqual(sparse["height"], 0)
            self.assertEqual(relation(compact, sparse), values[:1])
            with compact._operation():
                empty = compact._commit(compact._finish(scope, compact._update(sparse, scope,
                    {values[0][0]: (values[0][1], None)})))
            self.assertEqual((empty["height"], empty["count"]), (0, 0))
            for retained_root, entries in retained:
                self.assertEqual(relation(compact, retained_root), entries)
            with compact._operation():
                for key, value in values:
                    self.assertEqual(compact._get(root, scope, key), value)
                    self.assertEqual(compact._seek(root, scope, key), (key, value))
                self.assertIsNone(compact._seek(root, scope, values[-1][0], strict=True))
                self.assertIsNone(compact._seek(root, scope, (), reverse=True, strict=True))
                self.assertEqual(compact._seek(root, scope, values[2][0], strict=True), values[3])
                self.assertEqual(compact._seek(root, scope, values[2][0], reverse=True, strict=True), values[1])
            for invalid in ((True,), (False,), (1.0,), (None,), ("safe", True)):
                with self.subTest(key=invalid), self.assertRaisesRegex(IndexIntegrityError, "components"):
                    make(compact, [(invalid, {"chunk": "x"})])

            # Exact packing arithmetic is checked against the canonical encoder,
            # including every prefix/suffix split and both row types.
            leaf_items = [{"key": list(key), "value": compact._encode(value)} for key, value in values]
            original_canonical = canonical_json_bytes
            def no_whole_page_encode(value):
                if isinstance(value, list) or (isinstance(value, dict) and set(value) & {"entries", "children", "key_prefix"}):
                    raise AssertionError("packing re-encoded a complete candidate page")
                return original_canonical(value)
            with mock.patch(__name__ + ".canonical_json_bytes", new=no_whole_page_encode):
                groups = list(compact._page_groups(leaf_items, "range-cell", prepared=True))
            for group, state in groups:
                with mock.patch.object(compact, "_compact_profile", side_effect=AssertionError("reprofiled finalized page")):
                    payload, used = compact._compact_payload("range-cell", group, prepared=state)
                    with compact._operation():
                        compact._seal(scope, "range-cell", group, prepared=state)
                self.assertEqual(used, len(canonical_json_bytes(payload)))
                self.assertLessEqual(used, compact.page_bytes)
                with self.assertRaisesRegex(IndexIntegrityError, "size accounting"):
                    compact._compact_payload("range-cell", group,
                        prepared=SimpleNamespace(**{**vars(state), "size": state.size + 1}))
            with compact._operation():
                logical = compact._node(root, scope, children=False)
                self.assertEqual(compact._compact_payload(root["kind"], logical["children"])[0],
                    {key: packed._load(root["digest"], root["kind"])[key] for key in ("key_prefix", "children")})
                record = compact._object(root["digest"], root["kind"])
                raw_bytes = len(canonical_json_bytes(record.body))
                logical_bytes = len(canonical_json_bytes(logical))
                self.assertEqual(record.cache_size, raw_bytes + logical_bytes + compact._VALIDATION_FLAG_BYTES)
                self.assertEqual(compact._cache_bytes, record.cache_size)
                with self.assertRaises(IndexIntegrityError):
                    compact._node({**root, "count": root["count"] + 1}, scope, children=False)
                with self.assertRaises(IndexIntegrityError):
                    compact._node(root, ("different-scope",), children=False)
            original_limit = compact.cache_bytes_limit
            try:
                compact.cache_bytes_limit = raw_bytes + compact._VALIDATION_FLAG_BYTES
                with compact._operation():
                    compact._node(root, scope, children=False)
                    self.assertNotIn(("object", root["digest"], root["kind"]), compact._cache)
                    self.assertLessEqual(compact._cache_bytes, compact.cache_bytes_limit)
            finally:
                compact.cache_bytes_limit = original_limit
            original_items_limit = compact.cache_items_limit
            try:
                compact.cache_items_limit = 1
                with compact._operation():
                    compact._node(root, scope)
                    record = compact._object(root["digest"], root["kind"])
                    self.assertEqual(record.cache_size, raw_bytes + logical_bytes + compact._VALIDATION_FLAG_BYTES)
                    self.assertEqual(compact._cache_bytes, record.cache_size)
                    self.assertTrue(record.children)
                    compact._node(root, scope)
                    self.assertEqual(compact._cache_bytes, record.cache_size)
            finally:
                compact.cache_items_limit = original_items_limit

            cell = make(compact, [(("shared", "Σ", 1), {"chunk": "a"}),
                                  (("shared", "Σ", 2 ** 80 + 7), {"chunk": "b"})])

            def forged(original, edit, *, resize=True):
                body = json.loads(canonical_json_bytes(packed._load(original["digest"], original["kind"])))
                edit(body)
                field = "entries" if body["kind"] == "range-cell" else "children"
                if resize:
                    body["used_bytes"] = len(canonical_json_bytes({"key_prefix": body["key_prefix"], field: body[field]}))
                digest = packed._store(body["kind"], **{name: value for name, value in body.items()
                    if name not in {"domain", "profile", "kind"}})
                return {name: body[name] for name in compact._SUMMARY - {"digest"}} | {"digest": digest}

            corruptions = (
                lambda body: body.update(page_codec="unknown-codec"),
                lambda body: body.update(key_prefix="not-a-list"),
                lambda body: body["key_prefix"].append(True),
                lambda body: body["entries"][0].__setitem__(0, [True]),
                lambda body: body["entries"][0].append(0),
                lambda body: body["entries"].reverse(),
                lambda body: body["entries"].__setitem__(1, body["entries"][0]),
                lambda body: body.update(count=body["count"] + 1),
                lambda body: body.update(used_bytes=0),
            )
            for ordinal, edit in enumerate(corruptions):
                broken = forged(cell, edit, resize=ordinal != len(corruptions) - 1)
                with self.subTest(corruption=ordinal), self.assertRaises(IndexIntegrityError):
                    relation(compact, broken)
                self.assertEqual((compact._cache, compact._pending, compact._depth), ({}, {}, 0))
            # A nonmaximal prefix reconstructs the same keys but is not this
            # codec's single canonical form. This is not a compression-ratio rule.
            def noncanonical(body):
                last = body["key_prefix"].pop()
                for entry in body["entries"]:
                    entry[0].insert(0, last)
            with self.assertRaisesRegex(IndexIntegrityError, "canonical"):
                relation(compact, forged(cell, noncanonical))
            huge = forged(cell, lambda body: body["entries"].extend(body["entries"] * 1000))
            with mock.patch.object(compact, "_common_key_prefix", side_effect=AssertionError("expanded oversized page")):
                with self.assertRaisesRegex(IndexIntegrityError, "page bytes"):
                    relation(compact, huge)
            for edit in (lambda body: body["children"][0].__setitem__(2, True),
                         lambda body: body["children"][0].__setitem__(3, [True]),
                         lambda body: body.update(first=[True])):
                with self.assertRaises(IndexIntegrityError):
                    relation(compact, forged(root, edit))
            with compact._operation(), mock.patch.object(compact, "_common_key_prefix",
                    side_effect=AssertionError("expanded wrong-scope page")):
                with self.assertRaisesRegex(IndexIntegrityError, "scope/summary"):
                    compact._node(root, ("not-the-authenticated-scope",))
            with self.assertRaises(IndexIntegrityError):
                relation(plain, cell)
            with compact._operation():
                self.assertEqual(list(compact._items(make(plain, values[:1]), scope)), values[:1])

            connection.execute("SAVEPOINT compact_fault")
            try:
                with compact._operation():
                    body = compact._node(root, scope, children=False)
                    unvisited = body["children"][-1]
                    connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (unvisited["digest"],))
                    with self.assertRaises(IndexIntegrityError):
                        compact._node(root, scope, children=True)
            finally:
                connection.execute("ROLLBACK TO compact_fault")
                connection.execute("RELEASE compact_fault")
            relation(compact, cell)
            connection.execute("SAVEPOINT compact_cold_fault")
            try:
                connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (cell["digest"],))
                with self.assertRaises(IndexIntegrityError):
                    relation(compact, cell)
            finally:
                connection.execute("ROLLBACK TO compact_cold_fault")
                connection.execute("RELEASE compact_cold_fault")

            # Source-qualified candidate proof, not merely self-roundtripping
            # encoded tuples. The ordinary logical relation is independently
            # rederived from supplied fields for both current and retained cuts.
            def source(revision, text):
                fields = {"id": "context.compact", "title": "qualified Σ", "content": text,
                          "relationships": "positive scale only; parent program preserved"}
                document = {"account": text, "known_omissions": ["No production custody claim."]}
                return SourceProjection(PROJECT, MISSION, "context", "context.compact", revision,
                    hashlib.sha256(canonical_json_bytes(document)).hexdigest(), revision, document,
                    {"root": fields, "delegated": {**fields, "content": "delegated: " + text}}, selected_at_commit=revision)

            first, second = source(2, "abc Straße İ " + "x" * 400), source(9, "shift abc Straße İ " + "x" * 400)
            initial = (("current_at_cut", first), ("retained_history", first))
            final = (("current_at_cut", second), ("retained_history", first), ("retained_history", second))
            expected = {"before": list(entry for selected, item in initial for entry in source_entries(item, selected)),
                        "after": list(entry for selected, item in final for entry in source_entries(item, selected))}
            # Discard only the prepared handoff in the control. It exercises
            # the former direct-sealing route through the SAME writer, rather
            # than copying a second codec or comparing merely logical output.
            with (closing(sqlite3.connect(":memory:")) as prepared_db,
                  closing(sqlite3.connect(":memory:")) as unprepared_db):
                parity_packed = [_PackedPostingDiscriminator(db) for db in (prepared_db, unprepared_db)]
                parity = [_MultiwayRangeDiscriminator(store, page_bytes=1024, compact_page_keys=True)
                          for store in parity_packed]

                def stored_bytes(db):
                    return db.execute("SELECT digest,kind,body FROM packed_posting_experiment ORDER BY digest").fetchall()

                def equal_physical(roots):
                    self.assertEqual(roots[0], roots[1])
                    self.assertEqual(stored_bytes(prepared_db), stored_bytes(unprepared_db))

                direct_seal = parity[1]._seal
                def unprepared_seal(selected_scope, kind, items, *, prepared=None):
                    return direct_seal(selected_scope, kind, items)

                with mock.patch.object(parity[1], "_seal", new=unprepared_seal):
                    for entries in ([], values[:1], values):
                        roots = [make(engine, entries) for engine in parity]
                        equal_physical(roots)
                    for changes in (
                        {values[10][0]: (values[10][1], {"chunk": "edited", "ordinal": 10})},
                        {key: (value, None) for key, value in values[1:] if key != values[10][0]},
                        {values[10][0]: ({"chunk": "edited", "ordinal": 10}, None)},
                        {values[0][0]: (values[0][1], None)},
                    ):
                        for ordinal, engine in enumerate(parity):
                            with engine._operation():
                                roots[ordinal] = engine._commit(engine._finish(scope,
                                    engine._update(roots[ordinal], scope, changes)))
                        equal_physical(roots)
                occurrences = [_OccurrenceRangeDiscriminator(store, compact_page_keys=True) for store in parity_packed]
                direct_seal = occurrences[1]._seal
                with mock.patch.object(occurrences[1], "_seal", new=unprepared_seal):
                    roots = [engine.build(initial) for engine in occurrences]
                    equal_physical(roots)
                    roots = [engine.replace_source(selected_root, OwnerContentDelta(
                        removed_current=(first,), added_current=(second,), added_retained=(second,)))
                        for engine, selected_root in zip(occurrences, roots)]
                    equal_physical(roots)
            candidate = _OccurrenceRangeDiscriminator(packed, compact_page_keys=True)
            connection.commit()
            connection.execute("BEGIN")
            initial_root = candidate.build(initial)
            final_root = candidate.replace_source(initial_root, OwnerContentDelta(
                removed_current=(first,), added_current=(second,), added_retained=(second,)))
            for candidate_root, inventory, label in ((initial_root, initial, "before"), (final_root, final, "after")):
                self.assertEqual(candidate.audit_sources(candidate_root, inventory), len(expected[label]))
                observed = [(directory, posting.key, posting._canonical_bytes()) for directory, posting in candidate.iter_entries(candidate_root)]
                wanted = sorted((directory, posting.key, posting._canonical_bytes()) for directory, posting in expected[label])
                self.assertEqual(observed, wanted)
                for selected in ("current_at_cut", "retained_history"):
                    prefix = ("lexical", PROJECT, MISSION, selected, "root", "context", "content")
                    view = _LayoutSearchDiscriminator(candidate, candidate_root)
                    keys, after = [], None
                    while True:
                        page, more = view.page(prefix, "STRASSE", 1, after=after)
                        keys.extend(posting.key for posting in page)
                        self.assertEqual((candidate._cache, candidate._pending, candidate._depth), ({}, {}, 0))
                        if not more:
                            break
                        after = page[-1].key
                    self.assertEqual(keys, sorted((item.kind, item.identity, item.revision)
                        for scope_name, item in inventory if scope_name == selected))
            for experiment in (compact, candidate):
                self.assertEqual((experiment._cache, experiment._pending, experiment._depth), ({}, {}, 0))
                self.assertLessEqual(experiment.peak_cache_items, experiment.cache_items_limit)
                self.assertLessEqual(experiment.peak_cache_bytes, experiment.cache_bytes_limit)
            return {"plain_relation_parity": 1, "source_relation_and_qualifications": 1,
                "canonical_grammar_and_type_refusal": 1, "preexpansion_bound_verified": 1,
                "split_merge_collapse_noop_old_roots": 1, "missing_cold_and_unrouted_child_refusal": 1,
                "combined_cache_charge_and_overbudget_refusal": 1, "page_close_and_continuation": 1,
                "growth_height": root["height"], "growth_memberships": len(values)}

    def test_compact_page_key_codec_guards(self):
        self._native_json_guards()
        self._compact_page_guards()

    def _occurrence_comparison(self):
        from research_core import owner_content_access as access_module
        from research_core.owner_content_access import OwnerContentDelta, SourceProjection, capture_source_projections, source_entries

        def source(ordinal, revision, content):
            owner = f"context.occurrence.{ordinal:02}"
            fields = {"id": owner, "title": "qualified scale", "content": content,
                      "relationships": "requires positive-rooted scale; does not exclude the parent program"}
            document = {"account": content, "known_omissions": ["contour normalization remains qualified"]}
            return SourceProjection(PROJECT, MISSION, "context", owner, revision,
                hashlib.sha256(canonical_json_bytes(document)).hexdigest(), revision, document,
                {"root": fields, "delegated": {**fields, "content": "delegated: " + content}},
                selected_at_commit=revision)

        def qualified_sources(current, retained):
            return tuple((selected, item) for selected, sources in (("current_at_cut", current), ("retained_history", retained))
                         for item in sources)

        def all_entries(current, retained):
            return tuple(entry for selected, item in qualified_sources(current, retained)
                         for entry in source_entries(item, selected))

        initial = [source(ordinal, 2, (f"abcde Straße common owner {ordinal}; " + "a" * 256)[:256]) for ordinal in range(8)]
        # Exact 256-codepoint accounts; lexical diversity is not inferred from
        # numeric owner labels. A single rare marker exercises stream seeking.
        initial[-1] = source(7, 2, initial[-1].fields["root"]["content"][:-4] + " qzx")
        current, retained = list(initial), list(initial)
        cuts, deltas = [(tuple(current), tuple(retained))], []
        contents = (initial[3].fields["root"]["content"].replace("abcde", "abxde"),
                    initial[3].fields["root"]["content"] + " qzx",
                    "prefix shift " + initial[3].fields["root"]["content"] + " qzx")
        for revision, content in zip((7, 11, 20), contents):
            old, new = current[3], source(3, revision, content)
            removed = tuple(source_entries(old, "current_at_cut"))
            added = tuple(chain(source_entries(new, "retained_history"), source_entries(new, "current_at_cut")))
            deltas.append((removed, added, OwnerContentDelta(
                removed_current=(old,), added_retained=(new,), added_current=(new,))))
            current[3] = new
            retained.append(new)
            cuts.append((tuple(current), tuple(retained)))
        expected = [all_entries(*cut) for cut in cuts]

        def assert_relation(experiment, root, entries, inventory=None):
            wanted = sorted((directory, posting.key, posting._canonical_bytes()) for directory, posting in entries)
            actual = [(directory, posting.key, posting._canonical_bytes()) for directory, posting in experiment.iter_entries(root)]
            self.assertEqual(actual, wanted)
            if inventory is not None:
                self.assertEqual(experiment.audit_sources(root, inventory), len(wanted))

        query_specs = [(selected, variant, query) for selected, variant in (
            ("current_at_cut", "root"), ("retained_history", "delegated"))
            for query in ("abcde", "qzx", "STRASSE", "common qzx", "a", "never-present")]

        def query(experiment, root, cut, selected, variant, text):
            sources = cut[0] if selected == "current_at_cut" else cut[1]
            wanted = sorted((item.kind, item.identity, item.revision) for item in sources
                            if variant in item.fields and text.casefold() in item.fields[variant]["content"].casefold())
            prefix = ("lexical", PROJECT, MISSION, selected, variant, "context", "content")
            reader, found, cursor, pages = _LayoutSearchDiscriminator(experiment, root), [], None, 0
            while True:
                page, more = reader.page(prefix, text, 1, after=cursor)
                pages += 1
                found.extend(posting.key for posting in page)
                if not more:
                    break
                self.assertEqual(len(page), 1)
                self.assertNotEqual(cursor, page[-1].key)
                cursor = page[-1].key
            self.assertEqual(found, wanted)
            return pages, len(found)

        results = []
        for mode in (4, 6):
            with closing(sqlite3.connect(":memory:")) as connection:
                packed = _PackedPostingDiscriminator(connection)
                experiment = (_OccurrenceRangeDiscriminator(packed) if mode == 6
                              else _MultiwayRangeDiscriminator(packed, position_mode="oversized_compact"))

                def measure(action):
                    return _measure_layout(self, packed, experiment, action)

                def build():
                    # Projection input exists independently; source sort and
                    # candidate ingestion BOTH belong to this measured build.
                    if mode == 6:
                        return experiment.build(qualified_sources(*cuts[0]))
                    with index_module._SortedEntries(expected[0], integrity_error=IndexIntegrityError) as ordered:
                        return experiment.build(ordered)

                if mode == 6:
                    connection.execute("BEGIN")  # The caller owns commit/rollback.
                root, build_cost = measure(build)
                bootstrap_buffers = dict(experiment.bootstrap_buffers)
                roots, updates = [root], []
                for removals, additions, source_delta in deltas:
                    if mode == 6:
                        # Observe the existing measured updates, not another
                        # replay. Recursive _get calls are not new probes.
                        original_get, get_depth, probes = experiment._get, 0, {}

                        def ordered_event_get(tree, scope, key):
                            nonlocal get_depth
                            outer = get_depth == 0
                            get_depth += 1
                            try:
                                value = original_get(tree, scope, key)
                            finally:
                                get_depth -= 1
                            if outer and scope == experiment._scope("events"):
                                identity = key[:4] + key[6:]
                                probes.setdefault(identity, []).append(key)
                                # These three updates add fresh retained keys;
                                # negative preimages must still be read.
                                self.assertIsNone(value)
                            return value

                        identities = {directory[1:3] + directory[4:] + posting.key[1:]
                                      for directory, posting in additions
                                      if directory[0] == "owner_inventory" and directory[3] == "retained_history"}
                        wanted_probes = {identity: sorted({identity[:4] + directory[6:] + identity[4:]
                            for directory, posting in chain(removals, additions)
                            if directory[0] == "lexical"
                            and (directory[1], directory[2], directory[4], directory[5], posting.key[1]) == identity[:-1]})
                            for identity in identities}
                        with (mock.patch.object(experiment, "_get", new=ordered_event_get),
                              mock.patch.object(access_module, "source_entries", side_effect=AssertionError("expanded source update")),
                              mock.patch.object(index_module, "entries_for_fields", side_effect=AssertionError("lexical Posting update")),
                              mock.patch.object(experiment, "_logical_scopes", side_effect=AssertionError("Posting reconstruction update"))):
                            root, cost = measure(lambda: experiment.replace_source(root, source_delta))
                        self.assertTrue(wanted_probes)
                        self.assertTrue(all(wanted_probes.values()))
                        self.assertEqual(probes, wanted_probes)
                        self.assertEqual(get_depth, 0)
                    else:
                        root, cost = measure(lambda: experiment.replace_source(root, removals, additions))
                    roots.append(root)
                    updates.append(cost)
                _, audit_cost = measure(lambda: [assert_relation(experiment, old_root, entries)
                    for old_root, entries in zip(roots, expected)])
                source_audit_cost = None
                if mode == 6:
                    def source_audits():
                        for old_root, cut, entries in zip(roots, cuts, expected):
                            self.assertEqual(experiment.audit_sources(old_root, qualified_sources(*cut)), len(entries))
                    _, source_audit_cost = measure(source_audits)
                query_results, query_cost = measure(lambda: [query(experiment, root, cuts[-1], *spec) for spec in query_specs])
                old_page = query(experiment, roots[0], cuts[0], "retained_history", "root", "abcde")
                retained_objects, retained_bytes = _layout_totals(connection)
                extra = {}
                if mode == 6:
                    self.assertEqual(bootstrap_buffers["pending_objects_peak"], 0)
                    self.assertLessEqual(bootstrap_buffers["tail_payload_bytes_peak"], 2 * experiment.page_bytes)
                    self.assertLess(bootstrap_buffers["source_group_logical_memberships_peak"], len(expected[0]))
                    self.assertEqual(bootstrap_buffers["source_groups"], 2 * len(initial))
                    self.assertEqual(bootstrap_buffers["logical_memberships"], len(expected[0]))
                    self.assertIsNone(experiment._bootstrap_scratch)
                    self.assertFalse(experiment._bootstrap_cursors)
                    # Small source-derived equivalence oracle, not a second
                    # builder: explicitly invoke the former empty+delta route.
                    # Bulk shape MAY differ; complete logical meaning may not.
                    def small_source(revision, text):
                        item = source(90, revision, text)
                        return replace(item, fields={variant: {
                            field: text if field == "content" else "" for field in fields
                        } for variant, fields in item.fields.items()})

                    small_old, small_empty, small_new = small_source(2, "ab"), small_source(5, ""), small_source(10, "ab c")
                    small_entries = all_entries((small_new,), (small_old, small_empty, small_new))
                    small_inventory = qualified_sources((small_new,), (small_old, small_empty, small_new))

                    def source_build(inventory, *, error=None):
                        # Bootstrap owns scratch now; prove that ownership on
                        # both success and exceptions, without passing it an
                        # already-expanded Posting/sort oracle.
                        from research_core import owner_content_access as access_module
                        opened, original_enter = [], index_module._SortedEntries.__enter__

                        def record_open(sorter):
                            result = original_enter(sorter)
                            opened.append((sorter, Path(sorter._directory.name)))
                            return result

                        with (mock.patch.object(index_module._SortedEntries, "__enter__", new=record_open),
                              mock.patch.object(access_module, "source_entries", side_effect=AssertionError("expanded source bootstrap")),
                              mock.patch.object(index_module, "entries_for_fields", side_effect=AssertionError("lexical Posting bootstrap")),
                              mock.patch.object(experiment, "_logical_scopes", side_effect=AssertionError("Posting reconstruction bootstrap"))):
                            if error is None:
                                built = experiment.build(inventory)
                            else:
                                with self.assertRaisesRegex((ValueError, RuntimeError), error):
                                    experiment.build(inventory)
                                built = None
                        self.assertEqual(len(opened), 1)
                        for sorter, path in opened:
                            self.assertIsNone(sorter._connection)
                            self.assertIsNone(sorter._directory)
                            self.assertFalse(path.exists())
                        self.assertIsNone(experiment._bootstrap_scratch)
                        self.assertEqual((experiment._depth, experiment._cache, experiment._pending, experiment._bootstrap_cursors),
                                         (0, {}, {}, set()))
                        return built

                    connection.execute("SAVEPOINT bootstrap_equivalence")
                    try:
                        empty_source_root = source_build(())
                        self.assertEqual(experiment.bootstrap_buffers["logical_memberships"], 0)
                        assert_relation(experiment, empty_source_root, (), ())
                        bulk_root = source_build(reversed(small_inventory))
                        self.assertEqual(experiment.bootstrap_buffers["logical_memberships"], len(small_entries))
                        equal_root = source_build(small_inventory + small_inventory)
                        self.assertEqual(equal_root, bulk_root)
                        self.assertEqual(experiment.bootstrap_buffers["logical_memberships"], len(small_entries))
                        retired_sources = (small_old, small_empty, replace(small_new, retired_at_commit=11))
                        retired_inventory = qualified_sources((), retired_sources)
                        retired_entries = all_entries((), retired_sources)
                        retired_bulk = source_build(retired_inventory)
                        self.assertEqual(experiment.bootstrap_buffers["logical_memberships"], len(retired_entries))
                        assert_relation(experiment, retired_bulk, retired_entries, retired_inventory)
                        self.assertEqual(query(experiment, retired_bulk, ((), retired_sources),
                                               "current_at_cut", "root", "ab"), (1, 0))
                        with experiment._operation():
                            empty_roots = {name: experiment._tree(experiment._scope(name), []) for name in experiment._NAMES}
                            empty_root = experiment._tree(experiment._ROOT, [((name,), empty_roots[name]) for name in experiment._NAMES])
                            delta_root = experiment.replace_source(empty_root, OwnerContentDelta(
                                added_retained=(small_old, small_empty, small_new), added_current=(small_new,)))
                            experiment._commit(delta_root)
                        assert_relation(experiment, bulk_root, small_entries, small_inventory)
                        assert_relation(experiment, delta_root, small_entries, small_inventory)
                        query(experiment, bulk_root, ((small_new,), (small_old, small_empty, small_new)),
                              "retained_history", "root", "ab")
                        # A genuine source cannot omit its inventory. Test
                        # missing inventory at the authenticated GRAPH owner,
                        # rather than manufacturing a partial SourceProjection.
                        missing_inventory = next(entry for entry in small_entries
                            if entry[0][0] == "owner_inventory" and entry[0][3:5] == ("current_at_cut", "root"))
                        with experiment._operation():
                            source_roots = experiment._roots(bulk_root)
                            ordinary = _MultiwayRangeDiscriminator.replace_source(experiment,
                                source_roots["ordinary"], (missing_inventory,), ())
                            broken = experiment._commit(experiment._edit(bulk_root, experiment._ROOT,
                                {("ordinary",): (source_roots["ordinary"], ordinary)}))
                        with self.assertRaisesRegex(IndexIntegrityError, "inventory is absent"):
                            tuple(experiment.iter_entries(broken))
                        with self.assertRaisesRegex(IndexIntegrityError, "inventory is absent"):
                            experiment.audit_sources(broken, small_inventory)
                        audit_guards = self._occurrence_audit_oracles(experiment, bulk_root, small_entries, small_inventory)
                    finally:
                        connection.execute("ROLLBACK TO bootstrap_equivalence")
                        connection.execute("RELEASE bootstrap_equivalence")
                    self.assertEqual(_layout_totals(connection), (retained_objects, retained_bytes))
                    # Failure after final pages have actually been written:
                    # scratch/operation cleanup is local, rollback is caller-
                    # owned and preserves its preexisting retained graph.
                    stores, original_store = [0], packed._store

                    def interrupted_store(kind, **payload):
                        digest = original_store(kind, **payload)
                        if kind == "range-cell":
                            stores[0] += 1
                            if stores[0] == 3:
                                raise RuntimeError("injected final-page bootstrap failure")
                        return digest

                    connection.execute("SAVEPOINT bootstrap_failure")
                    try:
                        with mock.patch.object(packed, "_store", new=interrupted_store):
                            source_build(small_inventory, error="final-page")
                        self.assertEqual(stores[0], 3)
                        self.assertGreater(_layout_totals(connection)[0], retained_objects)
                        self.assertTrue(connection.in_transaction)
                        self.assertEqual((experiment._depth, experiment._cache, experiment._pending, experiment._bootstrap_cursors),
                                         (0, {}, {}, set()))
                    finally:
                        connection.execute("ROLLBACK TO bootstrap_failure")
                        connection.execute("RELEASE bootstrap_failure")
                    self.assertEqual(_layout_totals(connection), (retained_objects, retained_bytes))
                    # Valid empty presence predicates isolate the two-head
                    # guard. With presence true the conflicting unrevisioned
                    # membership must independently fail before that guard.
                    multiple_heads = tuple(("current_at_cut", replace(item,
                        document={**item.document, "known_omissions": []})) for item in (small_old, small_new))
                    changed_fields = replace(small_old, fields={variant: {**fields, "content": "different"}
                        for variant, fields in small_old.fields.items()})
                    invalid_inputs = (
                        ((("current_at_cut", object()),), "source projections"),
                        ((("unsupported", small_old),), "revision scope"),
                        (multiple_heads, "current heads"),
                        (qualified_sources((small_old, small_new), ()), "membership collision"),
                        ((("current_at_cut", small_old), ("retained_history", replace(small_old, selected_at_commit=99))), "qualifications"),
                        ((("retained_history", small_old), ("retained_history", replace(small_old, selected_at_commit=99))), "membership collision"),
                        ((("retained_history", small_old), ("retained_history", changed_fields)), "qualifications"),
                    )
                    for invalid, message in invalid_inputs:
                        connection.execute("SAVEPOINT bootstrap_invalid")
                        try:
                            source_build(invalid, error=message)
                            self.assertTrue(connection.in_transaction)
                        finally:
                            connection.execute("ROLLBACK TO bootstrap_invalid")
                            connection.execute("RELEASE bootstrap_invalid")
                    self.assertEqual(_layout_totals(connection), (retained_objects, retained_bytes))
                    # A closed caller transaction is rejected before any
                    # physical write, independently of the main retained DB.
                    with closing(sqlite3.connect(":memory:")) as unowned:
                        unowned_packed = _PackedPostingDiscriminator(unowned)
                        unowned_view = _OccurrenceRangeDiscriminator(unowned_packed)
                        with mock.patch.object(index_module._SortedEntries, "__enter__", side_effect=AssertionError("unowned scratch")):
                            with self.assertRaisesRegex(IndexIntegrityError, "caller transaction"):
                                unowned_view.build(small_inventory)
                        self.assertEqual(_layout_totals(unowned), (0, 0))
                    bootstrap_buffers.update(source_equivalence_verified=1, caller_rollback_verified=1,
                        group_qualification_guards_verified=1, transaction_guard_verified=1,
                        equal_duplicates_coalesce_verified=1, direct_sources_without_posting_expansion_verified=1,
                        missing_inventory_graph_guard_verified=1, retired_only_partition_verified=1)
                    guarded_prefix = ("lexical", PROJECT, MISSION, "retained_history", "root", "context", "content")
                    with mock.patch.object(experiment, "_roots", side_effect=AssertionError("invalid cut read graph")):
                        for invalid_cut in (-1, True, "2", 1.5):
                            with self.assertRaisesRegex(ValueError, "origin cut"):
                                tuple(experiment.search_field(root, guarded_prefix, "a", origin_commit_at_most=invalid_cut))
                    bounded = tuple(experiment.search_field(root, list(guarded_prefix), "a", origin_commit_at_most=11))
                    self.assertEqual([posting.key for posting in bounded], sorted(
                        (item.kind, item.identity, item.revision) for item in retained
                        if item.origin_commit <= 11 and "a" in item.fields["root"]["content"].casefold()))
                    reuse = {"map_walks": 0, "vector_expansions": 0,
                             "aligned_bindings": 0, "gram_joins": 0, "direct_source_updates_verified": 1}
                    with experiment._operation():
                        local_roots = experiment._roots(root)
                        identity = (PROJECT, MISSION, "root", "context", current[3].identity, 20)
                        value = experiment._get(local_roots["occurrences"], experiment._scope("occurrences"), identity)
                    map_scope, map_digest = experiment._map_scope(identity[:-1]), value["map"]["digest"]
                    items, expand = experiment._items, experiment._vector_positions

                    def count_items(tree, scope, after=None):
                        if scope == map_scope and tree["digest"] == map_digest:
                            reuse["map_walks"] += 1
                        yield from items(tree, scope, after)

                    def count_expansion(*args):
                        reuse["vector_expansions"] += 1
                        return expand(*args)

                    with mock.patch.object(experiment, "_items", new=count_items):
                        with experiment._operation():
                            first_map = experiment._map_values(value, identity[:-1])
                            self.assertIs(first_map, experiment._map_values(value, identity[:-1]))
                            forged = {**value, "map": {**value["map"], "count": value["map"]["count"] + 1}}
                            with self.assertRaisesRegex(IndexIntegrityError, "summary"):
                                experiment._map_values(forged, identity[:-1])
                            with self.assertRaisesRegex(IndexIntegrityError, "scope"):
                                experiment._map_values(value, (*identity[:-2], "other-owner"))
                        self.assertEqual(reuse["map_walks"], 1)
                        self.assertEqual((experiment._cache, experiment._pending), ({}, {}))
                        del first_map
                        with experiment._operation():
                            experiment._map_values(value, identity[:-1])
                        self.assertEqual(reuse["map_walks"], 2)  # New request reauthenticates.
                        # Deliberately LOWER the test admission limit: oversized
                        # derived maps must not obtain an unaccounted side pool.
                        with mock.patch.object(experiment, "cache_bytes_limit", 1), experiment._operation():
                            experiment._map_values(value, identity[:-1])
                            experiment._map_values(value, identity[:-1])
                            self.assertFalse(experiment._cache)
                        self.assertEqual(reuse["map_walks"], 4)
                        with experiment._operation(), mock.patch.object(experiment, "_vector_positions", new=count_expansion):
                            prepared = experiment._prepared_occurrence(identity, value)
                            current_inventory = experiment._inventory_at(local_roots, prepared, "current_at_cut")
                            experiment._inventory_at(local_roots, prepared, "retained_history")
                            logical = list(experiment._logical_scopes(prepared, ("current_at_cut", "retained_history")))
                            self.assertEqual(reuse["vector_expansions"], len(prepared.facts))
                            self.assertEqual(len(logical), 2 * len(prepared.facts))
                            other_scope_bytes = logical[1][1]._canonical_bytes()
                            logical[0][1].metadata["selected_at_commit"] = -999
                            self.assertEqual(logical[1][1]._canonical_bytes(), other_scope_bytes)
                            bad_inventory = (current_inventory[0], replace(current_inventory[1], metadata={
                                **current_inventory[1].metadata, "selected_at_commit": 999}))
                            changed_ordinary = _MultiwayRangeDiscriminator.replace_source(experiment,
                                local_roots["ordinary"], (current_inventory,), (bad_inventory,))
                            changed_scope = {**local_roots, "ordinary": changed_ordinary}
                            experiment._inventory_at(changed_scope, prepared, "retained_history")
                            with self.assertRaisesRegex(IndexIntegrityError, "qualifications"):
                                experiment._inventory_at(changed_scope, prepared, "current_at_cut")
                        self.assertEqual(reuse["map_walks"], 5)
                    resolve, join = experiment._resolved_occurrence, experiment._joined_occurrence

                    def count_resolve(*args, **kwargs):
                        reuse["aligned_bindings"] += 1
                        return resolve(*args, **kwargs)

                    def count_join(*args, **kwargs):
                        reuse["gram_joins"] += 1
                        return join(*args, **kwargs)

                    with (mock.patch.object(experiment, "_resolved_occurrence", new=count_resolve),
                          mock.patch.object(experiment, "_joined_occurrence", new=count_join)):
                        joined = tuple(experiment.search_field(root,
                            ("lexical", PROJECT, MISSION, "current_at_cut", "root", "context", "content"), "abcde"))
                    self.assertEqual(reuse["aligned_bindings"], len(joined))
                    self.assertEqual(reuse["gram_joins"], 3 * len(joined))
                    self.assertEqual((experiment._cache, experiment._pending, experiment._depth), ({}, {}, 0))
                    reuse.update(bounded_map_reuse_verified=1, supplied_summary_scope_rechecked=1,
                        overbudget_refusal_verified=1, per_scope_inventory_and_metadata_verified=1)
                    # No-op and rejected preimages preserve exact published
                    # roots and the complete existing object table.
                    same_delta = OwnerContentDelta(removed_current=(current[3],), removed_retained=(current[3],),
                                                  added_current=(current[3],), added_retained=(current[3],))
                    with mock.patch.object(experiment, "_roots", side_effect=AssertionError("invalid input read graph")):
                        for invalid_delta, reason in (((), "OwnerContentDelta"),
                                (replace(same_delta, pending_capture_projection=True), "pending Capture"),
                                (OwnerContentDelta(added_current=(object(),)), "source projections"),
                                (OwnerContentDelta(removed_current=(current[3], current[3])), "duplicate"),
                                (OwnerContentDelta(added_current=(current[3], current[3])), "duplicate")):
                            with self.assertRaisesRegex(IndexIntegrityError, reason):
                                experiment.replace_source(root, invalid_delta)
                    same_root, noop_cost = measure(lambda: experiment.replace_source(root, same_delta))
                    self.assertEqual(same_root, root)
                    self.assertEqual((noop_cost["new_objects"], noop_cost["new_encoded_bytes"]), (0, 0))
                    incomplete = replace(current[3], fields={variant: {**fields, "content": ""}
                        for variant, fields in current[3].fields.items()})
                    with self.assertRaisesRegex(IndexIntegrityError, "preimage"):
                        experiment.replace_source(root, replace(same_delta, removed_current=(incomplete,)))
                    bad = replace(current[3], payload_digest="f" * 64)
                    with self.assertRaisesRegex(IndexIntegrityError, "collision"):
                        experiment.replace_source(root, OwnerContentDelta(added_current=(bad,)))
                    mismatched = replace(current[3], selected_at_commit=99)
                    with self.assertRaisesRegex(IndexIntegrityError, "current/retained.*qualifications"):
                        experiment.replace_source(root, OwnerContentDelta(removed_current=(current[3],), added_current=(mismatched,)))
                    # Once the first update has happened, replaying its exact
                    # old-current removal cannot silently select it again.
                    with self.assertRaisesRegex(IndexIntegrityError, "preimage"):
                        experiment.replace_source(root, deltas[-1][2])
                    self.assertEqual(_layout_totals(connection), (retained_objects, retained_bytes))

                    # Authenticated equivalent vector encodings are valid old
                    # preimages. A stored bool masquerading as integer offset
                    # is NOT equivalent, even where Python equality says so.
                    for fault in ("absolute", "compact", "bool"):
                        connection.execute("SAVEPOINT source_update_encoding")
                        try:
                            with experiment._operation():
                                original_roots = experiment._roots(root)
                                owner = (PROJECT, MISSION, "root", "context", current[3].identity)
                                identity = owner + (current[3].revision,)
                                binding = experiment._get(original_roots["occurrences"], experiment._scope("occurrences"), identity)
                                facts = experiment._map_values(binding, owner)
                                key = ("id", "c") if fault == "bool" else ("content", "a")
                                scope = ("lexical", *owner[:2], "current_at_cut", *owner[2:4], *key)
                                positions = experiment._vector_positions(facts[key], scope, binding["lengths"][key[0]])
                                if fault == "compact":
                                    runs = []
                                    for before, after in pairwise(positions):
                                        gap = after - before
                                        if runs and runs[-1][0] == gap:
                                            runs[-1][1] += 1
                                        else:
                                            runs.append([gap, 1])
                                    alternate = {"first": positions[0], "count": len(positions), "gaps": runs}
                                else:
                                    alternate = {"positions": list(positions)}
                                    if fault == "bool":
                                        self.assertEqual(positions[0], 0)
                                        alternate["positions"][0] = False
                                changed_map = experiment._tree(experiment._map_scope(owner),
                                    ((found, alternate if found == key else value) for found, value in facts.items()))
                                changed_binding = {**binding, "map": changed_map}
                                changed_occurrences = experiment._edit(original_roots["occurrences"], experiment._scope("occurrences"),
                                    {identity: (binding, changed_binding)})
                                altered_root = experiment._commit(experiment._edit(root, experiment._ROOT,
                                    {("occurrences",): (original_roots["occurrences"], changed_occurrences)}))
                            changes_before = connection.total_changes
                            if fault == "bool":
                                with self.assertRaisesRegex(IndexIntegrityError, "preimage.*positions"):
                                    experiment.replace_source(altered_root, same_delta)
                                self.assertEqual(connection.total_changes, changes_before)
                            else:
                                canonical_root = experiment.replace_source(altered_root, same_delta)
                                assert_relation(experiment, canonical_root, expected[-1], qualified_sources(*cuts[-1]))
                                assert_relation(experiment, altered_root, expected[-1], qualified_sources(*cuts[-1]))
                            self.assertEqual((experiment._cache, experiment._pending, experiment._depth), ({}, {}, 0))
                        finally:
                            connection.execute("ROLLBACK TO source_update_encoding")
                            connection.execute("RELEASE source_update_encoding")
                    self.assertEqual(_layout_totals(connection), (retained_objects, retained_bytes))
                    connection.execute("SAVEPOINT source_update_failure")
                    try:
                        stored_before = connection.total_changes
                        class InterruptedUpdateConnection:
                            def __getattr__(self, name):
                                return getattr(connection, name)

                            def execute(self, statement, *args, **kwargs):
                                cursor = connection.execute(statement, *args, **kwargs)
                                if (statement.startswith("INSERT INTO packed_posting_experiment ")
                                        and connection.total_changes > stored_before):
                                    raise RuntimeError("injected source-update persistence failure")
                                return cursor

                        failed_source = source(3, 41, current[3].fields["root"]["content"] + " failure sentinel")
                        with mock.patch.object(packed, "connection", new=InterruptedUpdateConnection()):
                            with self.assertRaisesRegex(RuntimeError, "source-update persistence"):
                                experiment.replace_source(root, OwnerContentDelta(removed_current=(current[3],),
                                    added_current=(failed_source,), added_retained=(failed_source,)))
                        self.assertGreater(connection.total_changes, stored_before)
                        self.assertTrue(connection.in_transaction)
                        self.assertEqual((experiment._cache, experiment._pending, experiment._depth), ({}, {}, 0))
                    finally:
                        connection.execute("ROLLBACK TO source_update_failure")
                        connection.execute("RELEASE source_update_failure")
                    self.assertEqual(_layout_totals(connection), (retained_objects, retained_bytes))
                    reuse.update(direct_source_preimages_verified=1, alternate_vector_preimages_verified=1,
                                 duplicate_and_replay_refusal_verified=1, pending_capture_before_graph_verified=1,
                                 source_update_caller_rollback_verified=1)

                    # Metadata-only replacement at an existing retained key:
                    # the exact qualifications change, but field maps and
                    # presence events are byte-identical. Then insert revision
                    # 9 out of order, proving actual gapped inventory handling.
                    selected = replace(initial[3], selected_at_commit=23, retired_at_commit=24)
                    metadata_root, metadata_cost = measure(lambda: experiment.replace_source(root,
                        OwnerContentDelta(removed_retained=(initial[3],), added_retained=(selected,))))
                    with experiment._operation():
                        before_roots, after_roots = experiment._roots(root), experiment._roots(metadata_root)
                        self.assertEqual(before_roots["events"], after_roots["events"])
                        self.assertEqual(before_roots["current"], after_roots["current"])
                        owner = (PROJECT, MISSION, "root", "context", initial[3].identity)
                        binding_before = experiment._get(before_roots["occurrences"], experiment._scope("occurrences"), owner + (2,))
                        binding_after = experiment._get(after_roots["occurrences"], experiment._scope("occurrences"), owner + (2,))
                        self.assertEqual(binding_before["map"], binding_after["map"])
                        self.assertNotEqual(binding_before["source"], binding_after["source"])
                    adjusted = tuple(selected if item == initial[3] else item for item in retained)
                    assert_relation(experiment, metadata_root, all_entries(current, adjusted), qualified_sources(current, adjusted))
                    middle = source(3, 9, "abcde qzx wrong positional abc--bcd--cde")
                    middle_root = experiment.replace_source(metadata_root, OwnerContentDelta(added_retained=(middle,)))
                    with experiment._operation():
                        old_events = experiment._roots(metadata_root)["events"]
                        new_events = experiment._roots(middle_root)["events"]
                        boundary = (PROJECT, MISSION, "root", "context", "content", "bx", middle.identity)
                        self.assertEqual(experiment._get(old_events, experiment._scope("events"), boundary + (11,)),
                                         {"present": False})
                        self.assertEqual(experiment._get(new_events, experiment._scope("events"), boundary + (9,)),
                                         {"present": False})
                        self.assertIsNone(experiment._get(new_events, experiment._scope("events"), boundary + (11,)))
                    middle_cut = (tuple(current), adjusted + (middle,))
                    assert_relation(experiment, middle_root, all_entries(*middle_cut), qualified_sources(*middle_cut))
                    query(experiment, middle_root, middle_cut, "retained_history", "root", "abcde")
                    prefix = ("lexical", PROJECT, MISSION, "retained_history", "root", "context", "content")
                    # The positive 'a' interval starts at revision 2. Resuming
                    # inside it MUST find actual revision 9, not skip to a later
                    # presence event or invent revision 8.
                    page, _more = _LayoutSearchDiscriminator(experiment, middle_root).page(
                        prefix, "a", 1, after=("context", initial[3].identity, 7))
                    self.assertEqual(page[0].key, ("context", initial[3].identity, 9))
                    # A pure positional decoy contains every trigram but not
                    # the substring. This uses source-owned expected strings.
                    decoy = source(4, 3, "abc--bcd--cde")
                    decoy_root = experiment.replace_source(middle_root, OwnerContentDelta(added_retained=(decoy,)))
                    decoy_cut = (tuple(current), middle_cut[1] + (decoy,))
                    query(experiment, decoy_root, decoy_cut, "retained_history", "root", "abcde")
                    assert_relation(experiment, decoy_root, all_entries(*decoy_cut), qualified_sources(*decoy_cut))

                    # An inventory-only occurrence is a real absence boundary,
                    # not a missing source. Reappearance and removal of an
                    # interior retained occurrence repair both neighboring
                    # event transitions without assuming append-only history.
                    empty_document = {"known_omissions": []}
                    empty = SourceProjection(PROJECT, MISSION, "context", current[3].identity, 25,
                        hashlib.sha256(canonical_json_bytes(empty_document)).hexdigest(), 25, empty_document,
                        {variant: {field: "" for field in index_module.SEARCH_FIELDS}
                         for variant in ("root", "delegated")}, selected_at_commit=25)
                    empty_root = experiment.replace_source(root, OwnerContentDelta(removed_current=(current[3],),
                        added_current=(empty,), added_retained=(empty,)))
                    empty_current = tuple(empty if item == current[3] else item for item in current)
                    assert_relation(experiment, empty_root, all_entries(empty_current, (*retained, empty)),
                                    qualified_sources(empty_current, (*retained, empty)))
                    restored = source(3, 31, "abcde qzx")
                    restored_root = experiment.replace_source(empty_root, OwnerContentDelta(removed_current=(empty,),
                        added_current=(restored,), added_retained=(restored,)))
                    restored_current = tuple(restored if item == empty else item for item in empty_current)
                    restored_cut = (restored_current, (*retained, empty, restored))
                    assert_relation(experiment, restored_root, all_entries(*restored_cut), qualified_sources(*restored_cut))
                    query(experiment, restored_root, restored_cut, "retained_history", "root", "abcde")
                    removed_middle_root = experiment.replace_source(middle_root, OwnerContentDelta(removed_retained=(middle,)))
                    assert_relation(experiment, removed_middle_root, all_entries(current, adjusted), qualified_sources(current, adjusted))
                    retired = replace(restored, retired_at_commit=35)
                    retired_root = experiment.replace_source(restored_root, OwnerContentDelta(
                        removed_current=(restored,), removed_retained=(restored,), added_retained=(retired,)))
                    retired_cut = (tuple(item for item in restored_current if item != restored), (*retained, empty, retired))
                    assert_relation(experiment, retired_root, all_entries(*retired_cut), qualified_sources(*retired_cut))
                    query(experiment, retired_root, retired_cut, "current_at_cut", "root", "qzx")

                    original_items, original_node = experiment._items, experiment._node
                    seek_calls = {"current": 0, "events": 0, "occurrences": 0}
                    original_seek = experiment._seek

                    def counted_seek(tree, scope, key, **kwargs):
                        if scope in tuple(experiment._scope(name) for name in seek_calls):
                            seek_calls[scope[-1]] += 1
                        return original_seek(tree, scope, key, **kwargs)

                    def no_scan(tree, scope, after=None):
                        if scope in tuple(experiment._scope(name) for name in seek_calls):
                            raise AssertionError("query restarted a full candidate inventory iterator")
                        yield from original_items(tree, scope, after)

                    def current_only(tree, scope, **kwargs):
                        if scope == experiment._scope("events"):
                            raise AssertionError("current query read retained presence events")
                        return original_node(tree, scope, **kwargs)

                    with (mock.patch.object(experiment, "_items", new=no_scan),
                          mock.patch.object(experiment, "_seek", new=counted_seek),
                          mock.patch.object(experiment, "_node", new=current_only)):
                        query(experiment, root, cuts[-1], "current_at_cut", "root", "qzx")
                    self.assertEqual(seek_calls["events"], 0)
                    with (mock.patch.object(experiment, "_items", new=no_scan),
                          mock.patch.object(experiment, "_seek", new=counted_seek)):
                        query(experiment, middle_root, middle_cut, "retained_history", "root", "qzx")
                    self.assertGreater(seek_calls["events"], 0)

                    # Capture's delegated occurrence 0 and root occurrence 3
                    # coexist. Root 3->9 must not change delegated head/source.
                    capture = {"capture_id": "capture.occurrence", "project_id": PROJECT, "mission_id": MISSION,
                        "executive_epoch_id": "epoch.one", "capture_kind": "output", "observation_id": "observation.one",
                        "assignment_id": "assignment.one", "provenance": {}, "completion": {"state": "completed"}, "artifacts": []}
                    descriptor = {"id": "capture:capture.occurrence", "kind": "capture", "title": "capture.occurrence",
                        "capture_kind": "output", "origin_epoch_id": "epoch.one", "origin_epoch_state": "completed",
                        "late_classification": None, "cut_relation": "after_latest_checkpoint", "pending_state": "current_pending",
                        "native_lineage": None, "artifacts": [], "failed_interval_or_late_output": False,
                        "trust_class": "custody_descriptor", "completeness": "descriptor"}
                    captures = capture_source_projections(project_id=PROJECT, capture=capture, origin_commit=2,
                        root_descriptor=descriptor, projection_commit=3)
                    capture_root = experiment.replace_source(root, OwnerContentDelta(added_current=captures, added_retained=captures))
                    newer = capture_source_projections(project_id=PROJECT, capture=capture, origin_commit=2,
                        root_descriptor={**descriptor, "pending_state": "fully_covered"}, projection_commit=9)[1]
                    capture_changed = experiment.replace_source(capture_root, OwnerContentDelta(
                        removed_current=(captures[1],), added_current=(newer,), added_retained=(newer,)))
                    for variant, revision in (("delegated", 0), ("root", 9)):
                        directory = ("lexical", PROJECT, MISSION, "current_at_cut", variant, "capture", "id")
                        page, _more = _LayoutSearchDiscriminator(experiment, capture_changed).page(directory, "capture", 1)
                        self.assertEqual(page[0].key, ("capture", capture["capture_id"], revision))
                        self.assertEqual(page[0].source_origin_commit, 2)
                        self.assertEqual(page[0].origin_commit, 2 if variant == "delegated" else 9)
                        self.assertEqual(page[0].metadata["reference"]["revision"], 0)
                    assert_relation(experiment, capture_root, expected[-1] + all_entries(captures, captures),
                                    qualified_sources(*cuts[-1]) + qualified_sources(captures, captures))
                    assert_relation(experiment, capture_changed, expected[-1] + all_entries((captures[0], newer), (*captures, newer)),
                                    qualified_sources(*cuts[-1]) + qualified_sources((captures[0], newer), (*captures, newer)))
                    capture_inventory = qualified_sources((captures[0], newer), (*captures, newer))
                    capture_entries = all_entries((captures[0], newer), (*captures, newer))
                    bad_capture = replace(newer, inventory_metadata={"capture_descriptor": {
                        **newer.inventory_metadata["capture_descriptor"], "pending_state": "current_pending"}})
                    capture_extent = _layout_totals(connection)
                    with self.assertRaisesRegex(IndexIntegrityError, "preimage.*qualifications"):
                        experiment.replace_source(capture_changed, OwnerContentDelta(removed_current=(bad_capture,)))
                    self.assertEqual(_layout_totals(connection), capture_extent)
                    capture_bulk = source_build(reversed(capture_inventory))
                    self.assertEqual(experiment.bootstrap_buffers["logical_memberships"], len(capture_entries))
                    assert_relation(experiment, capture_bulk, capture_entries, capture_inventory)
                    wrong_descriptor = replace(newer, inventory_metadata={"capture_descriptor":
                        {**newer.inventory_metadata["capture_descriptor"], "pending_state": "current_pending"}})
                    with self.assertRaisesRegex(IndexIntegrityError, "ordinary relation"):
                        experiment.audit_sources(capture_changed, qualified_sources(*cuts[-1]) +
                            qualified_sources((captures[0], wrong_descriptor), (*captures, wrong_descriptor)))
                    connection.execute("SAVEPOINT bootstrap_capture_collision")
                    try:
                        source_build((("current_at_cut", newer), ("current_at_cut", wrong_descriptor)),
                                     error="membership collision")
                    finally:
                        connection.execute("ROLLBACK TO bootstrap_capture_collision")
                        connection.execute("RELEASE bootstrap_capture_collision")
                    bootstrap_buffers["capture_source_qualifications_verified"] = 1

                    # Missing/corrupt routed descendants must fail on the NEXT
                    # request, after the previous operation cache was cleared.
                    with experiment._operation():
                        bound_roots = experiment._roots(root)
                        binding = experiment._get(bound_roots["occurrences"], experiment._scope("occurrences"),
                            (PROJECT, MISSION, "root", "context", current[3].identity, 20))
                    directory = ("lexical", PROJECT, MISSION, "current_at_cut", "root", "context", "content", "qzx")
                    for digest in (binding["map"]["digest"], binding["source"], bound_roots["current"]["digest"]):
                        for damage in ("missing", "changed"):
                            connection.execute("SAVEPOINT occurrence_damage")
                            try:
                                if damage == "missing":
                                    connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (digest,))
                                else:
                                    connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (digest,))
                                with self.assertRaises(IndexIntegrityError):
                                    experiment.posting(root, directory, ("context", current[3].identity, 20))
                                with self.assertRaises(IndexIntegrityError):
                                    experiment.audit_sources(root, qualified_sources(*cuts[-1]))
                                self.assertEqual((experiment._cache, experiment._pending, experiment._depth), ({}, {}, 0))
                            finally:
                                connection.execute("ROLLBACK TO occurrence_damage")
                                connection.execute("RELEASE occurrence_damage")
                    # A rehashed omitted inverse event can be internally
                    # authenticated. Independent map/inverse audit, not a false
                    # negative-query guarantee, is what must reject omission.
                    connection.execute("SAVEPOINT missing_event")
                    try:
                        with experiment._operation():
                            event_key = (PROJECT, MISSION, "root", "context", "content", "qzx", current[3].identity, 11)
                            event_value = experiment._get(bound_roots["events"], experiment._scope("events"), event_key)
                            self.assertIsNotNone(event_value)
                            bad_events = experiment._edit(bound_roots["events"], experiment._scope("events"), {event_key: (event_value, None)})
                            broken = experiment._commit(experiment._edit(root, experiment._ROOT,
                                {("events",): (bound_roots["events"], bad_events)}))
                        with self.assertRaisesRegex(IndexIntegrityError, "inverse/field-map"):
                            tuple(experiment.iter_entries(broken))
                        with self.assertRaisesRegex(IndexIntegrityError, "inverse/field-map"):
                            experiment.audit_sources(broken, qualified_sources(*cuts[-1]))
                    finally:
                        connection.execute("ROLLBACK TO missing_event")
                        connection.execute("RELEASE missing_event")
                    connection.execute("SAVEPOINT missing_event_anchor")
                    try:
                        with experiment._operation():
                            anchor_identity = (PROJECT, MISSION, "root", "context", current[7].identity, 2)
                            anchor = experiment._get(bound_roots["occurrences"], experiment._scope("occurrences"), anchor_identity)
                            absent = experiment._edit(bound_roots["occurrences"], experiment._scope("occurrences"),
                                {anchor_identity: (anchor, None)})
                            broken = experiment._commit(experiment._edit(root, experiment._ROOT,
                                {("occurrences",): (bound_roots["occurrences"], absent)}))
                        with self.assertRaisesRegex(IndexIntegrityError, "positive event occurrence"):
                            tuple(experiment.search_field(broken, guarded_prefix, "qzx",
                                after=("context", current[7].identity, 0)))
                        with self.assertRaisesRegex(IndexIntegrityError, "inventory.*relation"):
                            experiment.audit_sources(broken, qualified_sources(*cuts[-1]))
                        self.assertEqual((experiment._cache, experiment._pending, experiment._depth), ({}, {}, 0))
                    finally:
                        connection.execute("ROLLBACK TO missing_event_anchor")
                        connection.execute("RELEASE missing_event_anchor")
                    self.assertEqual(_LayoutSearchDiscriminator(experiment, root).page(
                        guarded_prefix, "qzx", 1, after=("context", current[7].identity, 2)), ((), False))
                    # Outward generator cancellation also releases all proof
                    # state; the next request must authenticate afresh.
                    iterator = experiment.postings(root, directory)
                    self.assertIsNotNone(next(iterator))
                    iterator.close()
                    self.assertEqual((experiment._cache, experiment._pending, experiment._depth), ({}, {}, 0))
                    extra = {"noop": noop_cost, "metadata_update": metadata_cost, "reconstruction_reuse": reuse,
                        "source_shaped_all_roots_audit": source_audit_cost,
                        "bootstrap_buffers": bootstrap_buffers, "audit_guards": audit_guards,
                        "event_preimage_order_and_absence_reads_verified": 1,
                        "seek_calls": seek_calls, "current_avoids_retained_events": 1,
                        "independent_inverse_map_audit_verified": 1, "complete_preimages_verified": 1,
                        "gaps_and_interval_cursor_verified": 1, "variant_partitioned_capture_verified": 1,
                        "empty_reappearance_retirement_and_interior_removal_verified": 1,
                        "fresh_descendant_failure_cleanup_verified": 1}
                self.assertLessEqual(experiment.peak_cache_items, experiment.cache_items_limit)
                self.assertLessEqual(experiment.peak_cache_bytes, experiment.cache_bytes_limit)
                results.append({"variant": mode, "build": build_cost, "updates": updates,
                    "all_roots_audit": audit_cost, "queries": query_cost,
                    "query_pages": sum(item[0] for item in query_results), "query_items": sum(item[1] for item in query_results),
                    "old_query_pages": old_page[0], "old_query_items": old_page[1],
                    "logical_before": len(expected[0]), "logical_after": len(expected[-1]),
                    "initial_current_projected_utf8_bytes": sum(len(text.encode()) for item in initial
                        for fields in item.fields.values() for text in fields.values()),
                    "total_retained_objects": retained_objects, "total_retained_encoded_bytes": retained_bytes,
                    "page_payload_bytes": experiment.page_bytes, "cache_peak_items": experiment.peak_cache_items,
                    "cache_peak_encoded_bytes": experiment.peak_cache_bytes, **extra})
        return results

    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.execute(
            "CREATE TABLE owner_content_index_node ("
            "node_digest TEXT PRIMARY KEY, node_kind TEXT, node_json TEXT)"
        )

    def _view(self, descriptor=None):
        return index_module.OwnerContentIndex(
            self.connection, PROFILE, descriptor, integrity_error=IndexIntegrityError,
        )

    def _entries(
        self, owner_id, content, *, revision=1, origin=None,
        scope="retained_history", kind="evidence", variant="root", fields=None,
    ):
        reference = f"{kind}:{owner_id}@{revision}"
        return tuple(index_module.entries_for_fields(
            project_id=PROJECT, mission_id=MISSION, revision_scope=scope,
            variant=variant, kind=kind, owner_id=owner_id, revision=revision,
            reference=reference, payload_digest=hashlib.sha256(reference.encode()).hexdigest(),
            origin_commit=revision if origin is None else origin,
            fields={"content": content} if fields is None else fields,
        ))

    def _prefix(self, *, scope="retained_history", kind="evidence", field="content", variant="root"):
        return ("lexical", PROJECT, MISSION, scope, variant, kind, field)

    def _publish(self, entries, descriptor=None):
        index = self._view(descriptor)
        index.apply_entries(additions=entries)
        result = index.persist()
        self.connection.commit()
        return result

    def _keys(self, descriptor, query, **prefix_options):
        return tuple(item.key for item in self._view(descriptor).search_field(
            self._prefix(**prefix_options), query,
        ))

    def _rows(self):
        return dict((row[0], tuple(row[1:])) for row in self.connection.execute(
            "SELECT node_digest, node_kind, node_json FROM owner_content_index_node"
        ))

    def _body(self, digest):
        row = self.connection.execute(
            "SELECT node_json FROM owner_content_index_node WHERE node_digest = ?", (digest,),
        ).fetchone()
        self.assertIsNotNone(row)
        return json.loads(row[0])

    def _seal_fixture_node(self, body):
        """Rehash a test corruption so semantic validation, not just hashing, is exercised."""
        digest = index_module._hash(body)
        self.connection.execute(
            "INSERT OR REPLACE INTO owner_content_index_node VALUES (?, ?, ?)",
            (digest, body["kind"], canonical_json_bytes(body).decode("utf-8")),
        )
        return digest

    def _assert_staged_arena_reachable(self, mutation):
        """Independent small-fixture walk; never the production reclaim route."""
        reachable = set()
        seen = set()
        pending = [] if mutation.root_digest is None else [mutation.root_digest]
        while pending:
            digest = pending.pop()
            if digest in seen:
                continue
            seen.add(digest)
            node = mutation._new.get(digest)
            if node is None:
                body = self._body(digest)
            else:
                reachable.add(digest)
                body = node.body(PROFILE)
            pending.extend(child["digest"] for child in (body["left"], body["right"])
                           if child is not None)
            if body["kind"] == "directory":
                pending.append(body["value"]["root_digest"])
        self.assertEqual(set(mutation._new), reachable)
        self.assertEqual(mutation._unreferenced_new, set())
        references = {}
        if mutation.root_digest is not None:
            references[mutation.root_digest] = 1
        for node in mutation._new.values():
            targets = [child["digest"] for child in (node.left, node.right) if child is not None]
            if node.kind == "directory":
                targets.append(node.value["root_digest"])
            for digest in targets:
                references[digest] = references.get(digest, 0) + 1
        self.assertEqual(mutation._new_references, references)

    def _replace_single_directory_posting_root(self, descriptor, posting_body):
        directory = self._body(descriptor["root_digest"])
        self.assertIsNone(directory["left"])
        self.assertIsNone(directory["right"])
        directory["value"]["root_digest"] = self._seal_fixture_node(posting_body)
        return {**descriptor, "root_digest": self._seal_fixture_node(directory)}

    def test_current_replacement_preserves_retained_memberships_and_every_old_root(self):
        old_history = self._entries("evidence.program", "old lemma")
        old_current = self._entries("evidence.program", "old lemma", scope="current_at_cut")
        old_descriptor = self._publish(old_history + old_current)
        old_rows = self._rows()

        new_history = self._entries("evidence.program", "new lemma", revision=2)
        new_current = self._entries("evidence.program", "new lemma", revision=2, scope="current_at_cut")
        mutation = self._view(old_descriptor)
        mutation.apply_entries(removals=old_current, additions=new_history + new_current)
        new_descriptor = mutation.persist()
        self.connection.commit()

        self.assertNotEqual(old_descriptor, new_descriptor)
        self.assertEqual(self._keys(old_descriptor, "old", scope="current_at_cut"), (
            ("evidence", "evidence.program", 1),
        ))
        self.assertEqual(self._keys(new_descriptor, "old", scope="current_at_cut"), ())
        self.assertEqual(self._keys(new_descriptor, "new", scope="current_at_cut"), (
            ("evidence", "evidence.program", 2),
        ))
        self.assertEqual(self._keys(new_descriptor, "lemma"), (
            ("evidence", "evidence.program", 1), ("evidence", "evidence.program", 2),
        ))
        current_rows = self._rows()
        self.assertTrue(all(current_rows[digest] == row for digest, row in old_rows.items()))
        self._view(old_descriptor).verify_full()
        self._view(new_descriptor).verify_full()

    def test_positional_intersection_matches_literal_casefolded_substrings(self):
        bodies = {
            "evidence.contiguous": "abcde",
            "evidence.unordered": "abc--bcd--cde",
            "evidence.short-repeat": "aaa",
            "evidence.long-repeat": "aaaaa",
            "evidence.expanding-casefold": "Straße",
            "evidence.composed": "café",
            "evidence.decomposed": "cafe\u0301",
        }
        descriptor = self._publish(
            entry for owner, body in bodies.items() for entry in self._entries(owner, body)
        )
        for query in ("abcde", "aaaa", "A", "aa", "SS", "STRASSE", "é", "e\u0301", "absent"):
            with self.subTest(query=query):
                expected = tuple(
                    ("evidence", owner, 1) for owner in sorted(bodies)
                    if query.casefold() in bodies[owner].casefold()
                )
                self.assertEqual(self._keys(descriptor, query), expected)

        directory = index_module.lexical_directory_key(
            PROJECT, MISSION, "retained_history", "root", "evidence", "content", "ss",
        )
        folded = self._view(descriptor).posting(
            directory, ("evidence", "evidence.expanding-casefold", 1),
        )
        self.assertEqual(folded.positions, (4,))
        self.assertEqual(folded.field_length, len("strasse"))

    def test_complete_graph_audit_can_be_compared_with_independent_field_rederivation(self):
        documents = {
            "evidence.first": {"title": "Wide", "content": "abaß"},
            "evidence.second": {"title": "", "content": "ba"},
        }
        descriptor = self._publish(
            entry for owner, fields in documents.items()
            for entry in self._entries(owner, "", fields=fields)
        )
        expected = {}
        for owner, fields in documents.items():
            for field_name, original in fields.items():
                text = original.casefold()
                # Enumerate every short substring, then locate it independently.
                grams = {text[start:end] for start in range(len(text))
                         for end in range(start + 1, min(len(text), start + 3) + 1)}
                for gram in grams:
                    key = self._prefix(field=field_name) + (gram,)
                    positions = tuple(pos for pos in range(len(text)) if text.startswith(gram, pos))
                    expected[(key, ("evidence", owner, 1))] = (positions, len(text))

        audit = self._view(descriptor)
        observed = {(directory, posting.key): (posting.positions, posting.field_length)
                    for directory, posting in audit.iter_entries()}
        self.assertEqual(observed, expected)
        self.assertEqual(audit.verify_full(), {
            "directory_entries": len({directory for directory, _ in expected}),
            "posting_entries": len(expected),
        })
        self.assertEqual(descriptor["entry_count"], len({directory for directory, _ in expected}))

    def test_absent_directory_and_absent_posting_use_authenticated_paths(self):
        descriptor = self._publish(self._entries("evidence.first", "needle"))
        directory = self._prefix() + ("nee",)
        for action in (
            lambda view: tuple(view.search_field(self._prefix(), "zzz")),
            lambda view: view.posting(directory, ("evidence", "evidence.absent", 1)),
        ):
            with self.subTest(action=action):
                view = self._view(descriptor)
                self.assertFalse(action(view))
                self.assertGreater(view.node_reads, 0)

        self.connection.execute(
            "DELETE FROM owner_content_index_node WHERE node_digest = ?", (descriptor["root_digest"],),
        )
        with self.assertRaisesRegex(IndexIntegrityError, "absent node"):
            tuple(self._view(descriptor).search_field(self._prefix(), "zzz"))

    def test_missing_posting_node_is_not_a_negative_search_result(self):
        descriptor = self._publish(self._entries("evidence.first", "a"))
        directory = self._body(descriptor["root_digest"])
        self.connection.execute(
            "DELETE FROM owner_content_index_node WHERE node_digest = ?",
            (directory["value"]["root_digest"],),
        )
        with self.assertRaisesRegex(IndexIntegrityError, "absent node"):
            self._view(descriptor).posting(self._prefix() + ("a",), ("evidence", "missing", 1))

    def test_digest_mismatch_and_closed_descriptor_mismatch_reject(self):
        descriptor = self._publish(self._entries("evidence.first", "a"))
        for changes in (
            {"entry_count": descriptor["entry_count"] + 1},
            {"projection_profile_digest": "f" * 64},
            {"contract_version": True},
            {"additional_field": "not authorized"},
        ):
            with self.subTest(changes=changes), self.assertRaises(IndexIntegrityError):
                self._view({**descriptor, **changes})

        body = self._body(descriptor["root_digest"])
        canonical = canonical_json_bytes(body).decode("utf-8")
        self.assertEqual(index_module._hash(body), descriptor["root_digest"])
        # The same decoded meaning and digest cannot authorize noncanonical
        # bytes; strict decoding also still rejects duplicate/nonfinite JSON.
        for encoded in (
            json.dumps(body, indent=2, ensure_ascii=True),
            canonical[:-1] + ',"count":1}',
            canonical.replace('"count":1', '"count":NaN'),
        ):
            with self.subTest(encoded=encoded):
                self.connection.execute(
                    "UPDATE owner_content_index_node SET node_json = ? WHERE node_digest = ?",
                    (encoded, descriptor["root_digest"]),
                )
                with self.assertRaises(IndexIntegrityError):
                    self._view(descriptor)
        for changed in ({**body, "domain": "wrong"}, {**body, "scope": "wrong"}):
            self.connection.execute(
                "UPDATE owner_content_index_node SET node_json = ? WHERE node_digest = ?",
                (canonical_json_bytes(changed).decode("utf-8"), descriptor["root_digest"]),
            )
            # Its empty descriptor has a separate hash job, outside this load.
            empty_view = self._view()
            with mock.patch.object(index_module, "canonical_json_bytes", side_effect=AssertionError("encoded before cheap rejection")):
                with self.assertRaises(IndexIntegrityError):
                    empty_view._load(descriptor["root_digest"], "directory", ())
        body["value"]["entry_count"] += 1
        self.connection.execute(
            "UPDATE owner_content_index_node SET node_json = ? WHERE node_digest = ?",
            (canonical_json_bytes(body).decode("utf-8"), descriptor["root_digest"]),
        )
        with self.assertRaisesRegex(IndexIntegrityError, "digest"):
            self._view(descriptor)

    def test_rehashed_bad_positions_and_counts_are_rejected(self):
        descriptor = self._publish(self._entries("evidence.first", "a"))
        directory = self._body(descriptor["root_digest"])
        posting_digest = directory["value"]["root_digest"]
        posting = self._body(posting_digest)
        # Validation-only maintenance and returned decoding keep the same
        # closed-shape, identity, then lexical-bound rejection order.
        for changes, message in (
            ({"extra": True, "positions": [-1]}, "owner content posting value has an unknown shape"),
            ({"origin_commit": True, "positions": [1]}, "owner content posting identity, origin or positions are invalid"),
            ({"positions": [1]}, "owner content positions exceed the casefolded field"),
        ):
            for validate in (index_module._validate_posting_value, index_module._posting_from_value):
                with self.subTest(changes=changes, validate=validate.__name__):
                    with self.assertRaisesRegex(ValueError, "^" + message + "$"):
                        validate(tuple(posting["key"]), {**posting["value"], **changes}, tuple(posting["scope"]))
        corruptions = (
            ("negative position", lambda body: body["value"].update(positions=[-1])),
            ("duplicate position", lambda body: body["value"].update(positions=[0, 0])),
            ("outside field", lambda body: body["value"].update(positions=[1])),
            ("bool position", lambda body: body["value"].update(positions=[False])),
            ("false subtree count", lambda body: body.update(count=2)),
            ("false subtree height", lambda body: body.update(height=2)),
        )
        for name, corrupt in corruptions:
            with self.subTest(corruption=name):
                body = self._body(posting_digest)
                corrupt(body)
                forged = self._replace_single_directory_posting_root(descriptor, body)
                with self.assertRaises(IndexIntegrityError):
                    tuple(self._view(forged).search_field(self._prefix(), "a"))
                self.connection.rollback()

        directory = self._body(descriptor["root_digest"])
        directory["value"]["entry_count"] = 2
        forged = {**descriptor, "root_digest": self._seal_fixture_node(directory)}
        with self.assertRaisesRegex(IndexIntegrityError, "cardinality"):
            tuple(self._view(forged).search_field(self._prefix(), "a"))

    def test_rehashed_posting_order_and_child_summary_are_rejected(self):
        descriptor = self._publish(
            entry for owner in ("evidence.a", "evidence.b", "evidence.c")
            for entry in self._entries(owner, "a")
        )
        directory = self._body(descriptor["root_digest"])
        posting_digest = directory["value"]["root_digest"]
        for corruption in ("equal child key", "false child count"):
            with self.subTest(corruption=corruption):
                posting = self._body(posting_digest)
                self.assertIsNotNone(posting["left"])
                if corruption == "equal child key":
                    child = self._body(posting["left"]["digest"])
                    child["key"] = posting["key"]
                    posting["left"]["digest"] = self._seal_fixture_node(child)
                else:
                    posting["left"]["count"] += 1
                    posting["count"] += 1
                forged = self._replace_single_directory_posting_root(descriptor, posting)
                with self.assertRaises(IndexIntegrityError):
                    tuple(self._view(forged).postings(self._prefix() + ("a",)))
                self.connection.rollback()

    def test_paging_uses_numeric_revisions_and_the_frozen_descriptor(self):
        descriptor = self._publish(
            entry for revision in (10, 1, 2)
            for entry in self._entries("evidence.same", "needle", revision=revision)
        )
        first, more = index_module.OwnerContentIndex.page(
            self._view(descriptor).search_field(self._prefix(), "needle"), 2,
        )
        self.assertEqual(tuple(item.key[2] for item in first), (1, 2))
        self.assertTrue(more)
        successor = self._publish(
            self._entries("evidence.same", "needle", revision=3, origin=11), descriptor,
        )

        remaining, more = index_module.OwnerContentIndex.page(
            self._view(descriptor).search_field(self._prefix(), "needle", after=first[-1].key), 2,
        )
        self.assertEqual(tuple(item.key[2] for item in remaining), (10,))
        self.assertFalse(more)
        current = tuple(self._view(successor).search_field(self._prefix(), "needle", after=first[-1].key))
        self.assertEqual(tuple(item.key[2] for item in current), (3, 10))
        old_cut = tuple(self._view(successor).search_field(
            self._prefix(), "needle", origin_commit_at_most=2,
        ))
        self.assertEqual(tuple(item.key[2] for item in old_cut), (1, 2))

    def test_descriptor_inventory_retains_owners_with_no_lexical_membership(self):
        entries = []
        for revision in (10, 1, 2):
            with mock.patch.object(index_module, "_posting_from_value", side_effect=AssertionError("inventory validation constructed an outward Posting")):
                entries.extend(index_module.entries_for_inventory(
                    project_id=PROJECT, mission_id=MISSION, revision_scope="retained_history",
                    variant="root", kind="evidence", owner_id="evidence.empty",
                    revision=revision, reference=f"evidence:evidence.empty@{revision}",
                    payload_digest=hashlib.sha256(str(revision).encode()).hexdigest(),
                    origin_commit=revision,
                ))
            self.assertEqual(self._entries("evidence.empty", "", revision=revision), ())
        descriptor = self._publish(entries)
        directory = index_module.inventory_directory_key(
            PROJECT, MISSION, "retained_history", "root", "evidence",
        )
        page, more = index_module.OwnerContentIndex.page(self._view(descriptor).postings(directory), 2)
        self.assertEqual(tuple(posting.key[2] for posting in page), (1, 2))
        self.assertTrue(more)
        self.assertEqual(self._keys(descriptor, "empty"), ())
        with self.assertRaisesRegex(ValueError, "inventory"):
            tuple(self._view(descriptor).search_field(self._prefix(), ""))
        with self.assertRaisesRegex(ValueError, "^nonlexical postings cannot contain lexical positions$"):
            self._view().apply_entries(additions=((directory, replace(entries[0][1], positions=(0,))),))

    def test_removals_require_exact_preimages_and_replacements_require_removal(self):
        entries = self._entries("evidence.first", "a")
        self.assertEqual(len(entries), 1)
        directory, posting = entries[0]
        descriptor = self._publish(entries)
        before = self._rows()
        changed = replace(posting, payload_digest="f" * 64)
        missing = replace(posting, key=("evidence", "evidence.missing", 1))
        for removals, additions in (
            (((directory, missing),), ()),
            (((directory, changed),), ()),
            ((), ((directory, changed),)),
        ):
            with self.subTest(removals=removals, additions=additions):
                with self.assertRaises(IndexIntegrityError):
                    self._view(descriptor).apply_entries(removals=removals, additions=additions)
                self.assertEqual(self._rows(), before)

        unchanged = self._view(descriptor)
        unchanged.apply_entries(additions=entries)
        self.assertEqual(unchanged.persist(), descriptor)
        self.assertEqual(unchanged.nodes_written, 0)

        replacement = self._view(descriptor)
        replacement.apply_entries(removals=entries, additions=((directory, changed),))
        replaced = replacement.persist()
        self.assertEqual(self._view(replaced).posting(directory, posting.key).payload_digest, "f" * 64)
        self.assertEqual(self._view(descriptor).posting(directory, posting.key).payload_digest, posting.payload_digest)

    def test_five_presence_predicates_preserve_bool_meaning_without_harvesting_prose(self):
        def presence(kind, document, revision=1):
            with mock.patch.object(index_module, "_posting_from_value", side_effect=AssertionError("presence validation constructed an outward Posting")):
                return tuple(index_module.entries_for_presence(
                    project_id=PROJECT, mission_id=MISSION, kind=kind, owner_id=f"{kind}.first",
                    reference=f"{kind}:{kind}.first@{revision}", payload_digest=str(revision) * 64,
                    origin_commit=revision, document=document,
                ))

        candidate = presence("candidate", {
            "obligations": ["one"], "gaps": "legacy truthy field",
            "objections": {"legacy": False}, "circularity_risks": 1,
            "question": "not a fifth Candidate predicate",
        })
        context = presence("context", {
            "known_omissions": ["one"],
            "treatments": {"unfinished": {"question": "not a checkpoint pointer"}},
            "gaps": ["not a Context predicate"],
        })
        self.assertEqual({(directory[3], directory[4]) for directory, _ in candidate + context}, {
            ("candidate", "obligations"), ("candidate", "gaps"),
            ("candidate", "objections"), ("candidate", "circularity_risks"),
            ("context", "known_omissions"),
        })
        for value in (None, False, 0, "", [], {}):
            with self.subTest(value=value):
                self.assertEqual(presence("candidate", {"gaps": value}), ())
                self.assertEqual(presence("context", {"known_omissions": value}), ())
        self.assertEqual(presence("context", {"treatments": {"unfinished": "open"}}), ())
        self.assertEqual(presence("branch", {"obligations": ["not applicable"]}), ())

        descriptor = self._publish(candidate + context)
        mutation = self._view(descriptor)
        mutation.apply_entries(removals=candidate, additions=presence("candidate", {"gaps": ["new"]}, 2))
        successor = mutation.persist()
        observed = tuple(self._view(successor).iter_entries())
        self.assertEqual({directory[4] for directory, _ in observed}, {"gaps", "known_omissions"})
        self.assertEqual(len(tuple(self._view(descriptor).iter_entries())), 5)

    def test_input_and_returned_metadata_cannot_mutate_authenticated_cached_values(self):
        with mock.patch.object(index_module, "_posting_from_value", side_effect=AssertionError("field validation constructed an outward Posting")):
            directory, basic = self._entries("evidence.first", "a")[0]
        metadata = {"qualifications": ({"scope": ["fixed order", "π", -0.0, 1e-7]},)}
        supplied = replace(basic, metadata=metadata)

        class Scalar(Enum):
            REFERENCE = basic.reference
            DIGEST = basic.payload_digest
            ONE = 1
            ZERO = 0

        normalized = replace(
            basic, reference=Scalar.REFERENCE, payload_digest=Scalar.DIGEST,
            origin_commit=Scalar.ONE, source_origin_commit=Scalar.ONE,
            positions=(Scalar.ZERO,), field_length=Scalar.ONE,
            metadata=MappingProxyType({
                "nested": (MappingProxyType({"text": "π😀\x00\\\"", "values": (
                    -0.0, 1.0, 1e-7, 2 ** 80, 10 ** 100, True, None,
                )}),),
            }),
        )
        expected_normalized = {
            "reference": "evidence:evidence.first@1",
            "payload_digest": hashlib.sha256(b"evidence:evidence.first@1").hexdigest(),
            "origin_commit": 1, "source_origin_commit": 1,
            "positions": [0], "field_length": 1,
            "metadata": {"nested": [{"text": "π😀\x00\\\"", "values": [
                -0.0, 1.0, 1e-7, 2 ** 80, 10 ** 100, True, None,
            ]}]},
        }
        self.assertEqual(normalized.to_mapping(), expected_normalized)
        self.assertEqual(normalized._canonical_bytes(), canonical_json_bytes(expected_normalized))
        # Scratch may reuse the first canonical encoding only if it is byte
        # identical to the former normalized-value re-encoding. Non-metadata
        # Enums must still normalize before posting validation.
        for candidate in (basic, supplied, normalized):
            with self.subTest(posting=candidate):
                expected_bytes = canonical_json_bytes(candidate.to_mapping())
                self.assertEqual(candidate._canonical_bytes(), expected_bytes)
                with index_module._SortedEntries(((directory, candidate),)) as ordered:
                    stored = ordered._database().execute("SELECT value_json FROM entries").fetchone()[0]
                    self.assertEqual(stored.encode("utf-8"), expected_bytes)
                    self.assertEqual(next(ordered.iter_entries())[1].to_mapping(), candidate.to_mapping())
        detached = normalized.to_mapping()
        detached["metadata"]["nested"][0]["values"].append("caller mutation")
        self.assertNotEqual(detached, normalized.to_mapping())
        for candidate, error in (
            (replace(basic, metadata={"value": Scalar.ONE}), ValueError),
            (replace(basic, metadata={"value": float("nan")}), ValueError),
            (replace(basic, metadata={"value": float("inf")}), ValueError),
            (replace(basic, metadata={"value": b"unsupported"}), ValueError),
            (replace(basic, metadata={"value": "\ud800"}), UnicodeEncodeError),
            (replace(basic, reference=b"unsupported"), TypeError),
            (replace(basic, reference="\ud800"), UnicodeEncodeError),
        ):
            with self.subTest(invalid=candidate):
                with self.assertRaises(error):
                    candidate.to_mapping()
                with self.assertRaises(error):
                    with index_module._SortedEntries(((directory, candidate),)):
                        self.fail("invalid posting was accepted")
        mutation = self._view()
        serialized_nodes = []
        serialized_metadata = []

        def encode(value):
            if (isinstance(value, dict) and value.get("domain") == index_module._DOMAIN
                    and value.get("kind") in {"posting", "directory"}):
                serialized_nodes.append(value["kind"])
            if isinstance(value, dict) and set(value) == {"qualifications"}:
                serialized_metadata.append(value)
            return canonical_json_bytes(value)

        with mock.patch.object(index_module, "canonical_json_bytes", side_effect=encode), mock.patch.object(
            index_module, "_posting_from_value", side_effect=AssertionError("maintenance constructed an outward Posting"),
        ):
            mutation.apply_entries(additions=((directory, supplied),))
        self.assertEqual(serialized_nodes, ["posting", "directory"])
        self.assertEqual(serialized_metadata, [])
        metadata["qualifications"][0]["scope"].append("caller-side mutation")
        with mock.patch.object(index_module, "_posting_from_value", side_effect=AssertionError("persistence validation constructed an outward Posting")):
            descriptor = mutation.persist()
        for digest, (_kind, encoded) in self._rows().items():
            body = json.loads(encoded)
            self.assertEqual(encoded.encode("utf-8"), canonical_json_bytes(body))
            self.assertEqual(digest, index_module._hash(body))

        serialized_nodes.clear()
        with mock.patch.object(index_module, "canonical_json_bytes", side_effect=encode):
            view = self._view(descriptor)
            returned = view.posting(directory, basic.key)
        self.assertEqual(serialized_nodes, ["directory", "posting"])
        self.assertEqual(len(serialized_metadata), 1)  # Only the returned defensive copy.
        expected = {"qualifications": [{"scope": ["fixed order", "π", -0.0, 1e-7]}]}
        self.assertEqual(returned.metadata, expected)
        returned.metadata["qualifications"][0]["scope"].append("result-side mutation")
        self.assertEqual(view.posting(directory, basic.key).metadata, expected)
        self.assertEqual(self._view(descriptor).posting(directory, basic.key).metadata, expected)

        # Exercise _make itself: upstream Posting.to_mapping isolation must not
        # mask removal of this constructor's strict encode/decode boundary.
        direct_value = basic.to_mapping()
        direct_value["metadata"] = {"scope": ["direct constructor"]}
        direct = self._view()._make("posting", directory, basic.key, direct_value, None, None)
        direct_bytes = canonical_json_bytes(direct.body(PROFILE))
        direct_value["metadata"]["scope"].append("caller mutation")
        direct_value["positions"].append(1)
        self.assertEqual(canonical_json_bytes(direct.body(PROFILE)), direct_bytes)
        self.assertEqual(direct.digest, hashlib.sha256(direct_bytes).hexdigest())

        # A fresh detached read remains an exact removal preimage despite the
        # caller's original tuple/list representation and later alias edits.
        exact = view.posting(directory, basic.key)
        view.apply_entries(removals=((directory, exact),))
        self.assertEqual(view.persist(), index_module.empty_descriptor(PROFILE))

    def test_rare_and_absent_query_node_reads_do_not_scan_growing_posting_populations(self):
        descriptor = None
        observations = {"needle": [], "zzq": []}
        previous_size = 0
        for size in (96, 384):
            additions = [entry for ordinal in range(previous_size, size)
                         for entry in self._entries(f"evidence.ordinary.{ordinal:04}", "ordinary")]
            if descriptor is None:
                additions.extend(self._entries("evidence.rare", "needle"))
            descriptor = self._publish(additions, descriptor)
            for query in observations:
                statements = []
                self.connection.set_trace_callback(statements.append)
                try:
                    view = self._view(descriptor)
                    page, more = view.page(view.search_field(self._prefix(), query), 2)
                finally:
                    self.connection.set_trace_callback(None)
                self.assertEqual(tuple(posting.key[1] for posting in page),
                                 ("evidence.rare",) if query == "needle" else ())
                self.assertFalse(more)
                observations[query].append(view.node_reads)
                reads = [statement for statement in statements if statement.startswith("SELECT")]
                self.assertTrue(reads)
                self.assertTrue(all("WHERE node_digest = " in statement for statement in reads))
                self.assertEqual(len(reads), view.node_reads)
            previous_size = size

        for query, counts in observations.items():
            with self.subTest(query=query, node_reads=counts):
                self.assertLess(max(counts), 96)
                self.assertLessEqual(counts[1], counts[0] + 24)

    def test_persistence_uses_and_rolls_back_with_the_callers_transaction(self):
        descriptor = self._publish(self._entries("evidence.first", "a"))
        committed_rows = self._rows()
        mutation = self._view(descriptor)
        mutation.apply_entries(additions=self._entries("evidence.second", "new fact", revision=2))
        self.assertEqual(self._rows(), committed_rows)
        uncommitted = mutation.persist()
        self.assertTrue(self.connection.in_transaction)
        self.assertGreater(mutation.nodes_written, 0)
        self.assertEqual(self._keys(uncommitted, "new"), (("evidence", "evidence.second", 2),))

        self.connection.rollback()
        self.assertEqual(self._rows(), committed_rows)
        self.assertEqual(self._keys(descriptor, "a"), (("evidence", "evidence.first", 1),))
        with self.assertRaisesRegex(IndexIntegrityError, "absent node"):
            self._view(uncommitted)

    def test_staged_arena_reclaims_paths_after_each_stable_entry(self):
        mutation = self._view()
        entries = [entry for ordinal in range(24)
                   for entry in self._entries(f"evidence.staged.{ordinal:02}", "aba")]
        for entry in entries:
            mutation.apply_entries(additions=(entry,))
            self._assert_staged_arena_reachable(mutation)
        for entry in entries[::2]:
            mutation.apply_entries(removals=(entry,))
            self._assert_staged_arena_reachable(mutation)
        self.assertEqual(self._rows(), {})
        descriptor = mutation.persist()
        self._assert_staged_arena_reachable(mutation)
        self.assertEqual(self._view(descriptor).verify_full()["posting_entries"], len(entries) // 2)

    def test_staged_arena_duplicate_digest_and_remove_readd_preserve_edges(self):
        mutation = self._view()
        entries = [entry for ordinal in range(12)
                   for entry in self._entries(f"evidence.staged.{ordinal:02}", "aba")]
        mutation.apply_entries(additions=entries)
        original = mutation.descriptor()
        root = mutation._new[mutation.root_digest]
        before = dict(mutation._new_references)
        self.assertIs(mutation._make(
            root.kind, root.scope, root.key, root.value,
            None if root.left is None else root.left["digest"],
            None if root.right is None else root.right["digest"],
        ), root)
        self.assertEqual(mutation._new_references, before)
        self._assert_staged_arena_reachable(mutation)

        mutation.apply_entries(removals=entries)
        self.assertEqual(mutation.descriptor(), index_module.empty_descriptor(PROFILE))
        self.assertEqual(mutation._new, {})
        self._assert_staged_arena_reachable(mutation)
        mutation.apply_entries(additions=entries)
        self.assertEqual(mutation.descriptor(), original)
        self._assert_staged_arena_reachable(mutation)
        self.assertEqual(self._rows(), {})
        mutation.persist()
        persisted = self._rows()
        mutation.apply_entries(removals=entries, additions=entries)
        self.assertEqual(mutation.descriptor(), original)
        self._assert_staged_arena_reachable(mutation)
        self.assertEqual(mutation.persist(), original)
        self.assertEqual(self._rows(), persisted)
        self._view(original).verify_full()

        # A staged directory can point to a persisted posting node before that
        # identical posting digest is itself recreated in the staging arena.
        alias = self._view(original)
        root = alias._load(alias.root_digest, "directory", ())
        alias._make(root.kind, root.scope, root.key, root.value,
                    None if root.left is None else root.left["digest"],
                    None if root.right is None else root.right["digest"])
        posting = alias._load(root.value["root_digest"], "posting", root.key)
        self.assertNotIn(posting.digest, alias._new)
        self.assertEqual(alias._new_references[posting.digest], 1)
        alias._make(posting.kind, posting.scope, posting.key, posting.value,
                    None if posting.left is None else posting.left["digest"],
                    None if posting.right is None else posting.right["digest"])
        self.assertEqual(alias._new_references[posting.digest], 1)
        self._assert_staged_arena_reachable(alias)
        alias.apply_entries(removals=entries)
        self._assert_staged_arena_reachable(alias)
        self.assertEqual(alias._new, {})
        self.assertEqual(self._rows(), persisted)

    def test_staged_reclamation_preserves_unreclaimed_descriptor_and_node_bytes(self):
        old_history = self._entries("evidence.old", "old")
        old_current = self._entries("evidence.old", "old", scope="current_at_cut")
        old_descriptor = self._publish(old_history + old_current)
        old_rows = self._rows()
        reference_connection = sqlite3.connect(":memory:")
        self.addCleanup(reference_connection.close)
        self.connection.backup(reference_connection)
        reference = index_module.OwnerContentIndex(
            reference_connection, PROFILE, old_descriptor, integrity_error=IndexIntegrityError,
        )
        mutation = self._view(old_descriptor)
        additions = [entry for ordinal in range(24)
                     for scope in ("retained_history", "current_at_cut")
                     for entry in self._entries(f"evidence.staged.{ordinal:02}", "aba", scope=scope)]
        # Same AVL/hash implementation, with precisely the old arena retention
        # behavior; no second implementation or alternative persistence path.
        with mock.patch.object(reference, "_reclaim_unreferenced", return_value=None):
            reference.apply_entries(removals=old_current, additions=additions)
        mutation.apply_entries(removals=old_current, additions=additions)
        self._assert_staged_arena_reachable(mutation)
        self.assertGreater(len(reference._new), len(mutation._new))
        self.assertEqual(mutation.descriptor(), reference.descriptor())
        self.assertEqual(self._rows(), old_rows)
        self.assertEqual(dict((row[0], tuple(row[1:])) for row in reference_connection.execute(
            "SELECT node_digest, node_kind, node_json FROM owner_content_index_node"
        )), old_rows)
        self.assertEqual(mutation.persist(), reference.persist())
        self.assertEqual(self._rows(), dict((row[0], tuple(row[1:])) for row in reference_connection.execute(
            "SELECT node_digest, node_kind, node_json FROM owner_content_index_node"
        )))
        self.assertTrue(all(self._rows()[digest] == row for digest, row in old_rows.items()))
        self.assertEqual(self._keys(old_descriptor, "old", scope="current_at_cut"), (
            ("evidence", "evidence.old", 1),
        ))
        self.assertEqual(self._keys(mutation.descriptor(), "old", scope="current_at_cut"), ())
        self._view(old_descriptor).verify_full()
        self._view(mutation.descriptor()).verify_full()


    def test_bulk_bootstrap_matches_incremental_contents_queries_pages_and_old_roots(self):
        old = self._publish(self._entries("evidence.old", "old retained root"))
        entries = []
        bodies = {
            "evidence.a": "abcde", "evidence.b": "abc--bcd--cde",
            "evidence.ß": "Straße", "evidence.empty": "",
        }
        for identity, body in bodies.items():
            for revision in (2, 10):
                for variant in ("root", "delegated"):
                    entries.extend(self._entries(identity, body, revision=revision, variant=variant))
                    entries.extend(index_module.entries_for_inventory(
                        project_id=PROJECT, mission_id=MISSION, revision_scope="retained_history",
                        variant=variant, kind="evidence", owner_id=identity, revision=revision,
                        reference=f"evidence:{identity}@{revision}",
                        payload_digest=hashlib.sha256(f"evidence:{identity}@{revision}".encode()).hexdigest(),
                        origin_commit=revision,
                    ))
        entries.extend(index_module.entries_for_presence(
            project_id=PROJECT, mission_id=MISSION, kind="candidate", owner_id="candidate.first",
            reference="candidate:candidate.first@1", payload_digest="a" * 64,
            origin_commit=1, document={"gaps": ["unresolved qualification"]},
        ))
        incremental = self._publish(entries)
        committed_rows = self._rows()
        self.connection.execute("BEGIN")
        bulk = self._view()
        with index_module._SortedEntries(reversed(entries), integrity_error=IndexIntegrityError) as ordered:
            descriptor = bulk.bootstrap(ordered)
        self.assertTrue(self.connection.in_transaction)
        self.connection.commit()
        actual = self._view(descriptor)
        reference = self._view(incremental)
        self.assertEqual(
            [(directory, posting.to_mapping()) for directory, posting in actual.iter_entries()],
            [(directory, posting.to_mapping()) for directory, posting in reference.iter_entries()],
        )
        self.assertEqual(actual.verify_full(), reference.verify_full())

        def pages(view, query):
            result = []
            after = None
            while True:
                page, more = view.page(view.search_field(self._prefix(), query, after=after), 2)
                result.extend(posting.to_mapping() for posting in page)
                if not more:
                    return result
                self.assertEqual(len(page), 2)
                self.assertNotEqual(after, page[-1].key)
                after = page[-1].key

        for query in ("abcde", "abc", "SS", "Straße", "absent"):
            with self.subTest(query=query):
                self.assertEqual(pages(actual, query), pages(reference, query))
                self.assertEqual(
                    tuple(item.key for item in actual.search_field(self._prefix(), query, origin_commit_at_most=2)),
                    tuple(item.key for item in reference.search_field(self._prefix(), query, origin_commit_at_most=2)),
                )
        current_rows = self._rows()
        self.assertTrue(all(current_rows[digest] == value for digest, value in committed_rows.items()))
        self.assertEqual(self._keys(old, "retained"), (("evidence", "evidence.old", 1),))
        self._view(old).verify_full()
        additions = self._entries("evidence.after-bulk", "new qualification", revision=11)
        self.connection.execute("BEGIN")
        # Keep the very same bulk-building instance: its protected root must
        # participate in ordinary staged-edge accounting after bootstrap.
        bulk.apply_entries(additions=additions)
        self._assert_staged_arena_reachable(bulk)
        updated = bulk.persist()
        reference.apply_entries(additions=additions)
        updated_reference = reference.persist()
        self.connection.commit()
        self.assertEqual(
            [(directory, posting.to_mapping()) for directory, posting in self._view(updated).iter_entries()],
            [(directory, posting.to_mapping()) for directory, posting in self._view(updated_reference).iter_entries()],
        )
        self.assertEqual(self._keys(updated, "qualification"), (("evidence", "evidence.after-bulk", 11),))
        self.assertEqual(self._keys(descriptor, "qualification"), ())
        self._view(descriptor).verify_full()
        after_mutation = self._rows()
        self.assertTrue(all(after_mutation[digest] == value for digest, value in current_rows.items()))

    def test_sorted_entries_keep_python_tuple_order_first_equal_values_and_close_scratch(self):
        entries = []
        for mission in ('mission."quoted"', "mission.\\path", "mission.\x00", "mission.é", "mission.😀"):
            for identity in ('evidence."quoted"', "evidence.\\path", "evidence.\x00", "evidence.z", "evidence.é", "evidence.😀"):
                for revision in (10, 2 ** 63 + 17, 2):
                    entries.extend(index_module.entries_for_inventory(
                        project_id=PROJECT, mission_id=mission, revision_scope="retained_history",
                        variant="root", kind="evidence", owner_id=identity, revision=revision,
                        reference=f"evidence:{identity}@{revision}", payload_digest="a" * 64,
                        origin_commit=1,
                    ))
        directory, posting = entries[0]
        first = (directory, replace(posting, metadata={"integer": 1, "zero": -0.0}))
        equal = (directory, replace(posting, metadata={"integer": True, "zero": 0}))
        entries[0] = first
        expected = sorted(entries, key=lambda entry: (entry[0], entry[1].key))
        expected_groups = {}
        for key, _posting in expected:
            expected_groups[key] = expected_groups.get(key, 0) + 1
        opened = []
        paths = []
        connect = sqlite3.connect

        def scratch(*args, **kwargs):
            self.assertEqual(len(args), 1)
            path = Path(args[0])
            self.assertEqual(path.name, "main.sqlite3")
            self.assertTrue(path.parent.name.startswith("rh-owner-content-"))
            self.assertTrue(path.parent.is_dir())
            paths.append(path)
            connection = connect(*args, **kwargs)
            opened.append(connection)
            self.assertTrue(path.is_file())
            return connection

        before_databases = tuple(self.connection.execute("PRAGMA database_list"))
        encoded_values = 0

        def encode(value):
            nonlocal encoded_values
            if isinstance(value, dict) and set(value) == {
                "reference", "payload_digest", "origin_commit", "source_origin_commit",
                "positions", "field_length", "metadata",
            }:
                encoded_values += 1
            return canonical_json_bytes(value)

        with mock.patch.object(index_module.sqlite3, "connect", side_effect=scratch), mock.patch.object(
            index_module, "canonical_json_bytes", side_effect=encode,
        ):
            # Keep first ahead of its numerically equal duplicate, while the
            # remaining input deliberately differs from Python key order.
            with index_module._SortedEntries(
                (first, *reversed(entries[1:]), equal, first), integrity_error=IndexIntegrityError,
            ) as ordered:
                # Includes equal duplicate attempts: scratch encodes each
                # supplied value once, not again after strict normalization.
                self.assertEqual(encoded_values, len(entries) + 2)
                self.assertEqual(opened[-1].execute("PRAGMA cache_size").fetchone()[0], -2048)
                self.assertTrue(paths[-1].is_file())
                self.assertGreater(paths[-1].stat().st_size, 0)
                actual = list(ordered.iter_entries())
                self.assertEqual(
                    [(key, item.key) for key, item in actual],
                    [(key, item.key) for key, item in expected],
                )
                self.assertEqual(ordered.directory_count, len(expected_groups))
                self.assertEqual(list(ordered.groups()), list(expected_groups.items()))
                selected = next(item for key, item in actual if (key, item.key) == (directory, posting.key))
                self.assertEqual(canonical_json_bytes(selected.to_mapping()), canonical_json_bytes(first[1].to_mapping()))
            with self.assertRaises(IndexIntegrityError):
                with index_module._SortedEntries(
                    (first, (directory, replace(posting, payload_digest="b" * 64))),
                    integrity_error=IndexIntegrityError,
                ):
                    self.fail("unequal duplicate posting was accepted")
        failed_paths = []

        def fail_to_connect(path):
            failed_paths.append(Path(path))
            self.assertTrue(Path(path).parent.is_dir())
            raise sqlite3.OperationalError("fixture connection failure")

        with mock.patch.object(index_module.sqlite3, "connect", side_effect=fail_to_connect):
            with self.assertRaisesRegex(sqlite3.OperationalError, "fixture connection failure"):
                with index_module._SortedEntries((first,), integrity_error=IndexIntegrityError):
                    self.fail("failed scratch connection was accepted")
        self.assertEqual(len(opened), 2)
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")
        self.assertEqual(len(failed_paths), 1)
        for path in paths + failed_paths:
            self.assertFalse(path.exists())
            self.assertFalse(path.parent.exists())
        self.assertEqual(tuple(self.connection.execute("PRAGMA database_list")), before_databases)
        self.assertEqual(self._rows(), {})

        encoded_values = 0
        generated = index_module.entries_for_fields(
            project_id=PROJECT, mission_id=MISSION, revision_scope="retained_history",
            variant="root", kind="evidence", owner_id="evidence.generated",
            revision=1, reference="evidence:evidence.generated@1", payload_digest="b" * 64,
            origin_commit=1, fields={"content": "aba"},
        )
        with mock.patch.object(index_module, "canonical_json_bytes", side_effect=encode):
            with index_module._SortedEntries(generated) as ordered:
                count = ordered._database().execute("SELECT COUNT(*) FROM entries").fetchone()[0]
                self.assertEqual(count, 5)
                # Existing generator validation remains: one encoding there
                # and one in scratch, rather than the former three per value.
                self.assertEqual(encoded_values, 2 * count)

    def test_bulk_bootstrap_bypasses_incremental_arena_and_writes_only_final_balanced_nodes(self):
        entries = [entry for ordinal in range(257)
                   for entry in self._entries(f"evidence.bulk.{ordinal:03}", "aba")]
        expected_directories = len({directory for directory, _posting in entries})
        view = self._view()
        write_node = view._write_node
        observed = {"writes": 0, "module_depth": 0}

        def inspect_write(node):
            self.assertEqual(view._new, {})
            self.assertLessEqual(len(view._new_references), 1)
            self.assertEqual(view._unreferenced_new, set())
            frame = sys._getframe()
            depth = 0
            while frame is not None:
                depth += frame.f_code.co_filename == index_module.__file__
                frame = frame.f_back
            observed["module_depth"] = max(observed["module_depth"], depth)
            observed["writes"] += 1
            write_node(node)

        self.connection.execute("BEGIN")
        with (
            mock.patch.object(view, "apply_entries", side_effect=AssertionError("incremental bootstrap")),
            mock.patch.object(view, "_make", side_effect=AssertionError("staged bootstrap node")),
            mock.patch.object(view, "_write_node", side_effect=inspect_write),
            index_module._SortedEntries(reversed(entries), integrity_error=IndexIntegrityError) as ordered,
        ):
            descriptor = view.bootstrap(ordered)
        self.assertEqual(view._new, {})
        self.assertLessEqual(len(view._new_references), 1)
        self.assertLessEqual(len(view._cache), 512)
        self.assertGreater(observed["module_depth"], 0)
        self.assertLessEqual(observed["module_depth"], 2 * len(entries).bit_length() + 8)
        self.assertEqual(observed["writes"], len(entries) + expected_directories)
        self.assertEqual(len(self._rows()), observed["writes"])
        self.assertEqual(self._view(descriptor).verify_full(), {
            "directory_entries": expected_directories, "posting_entries": len(entries),
        })
        self.connection.rollback()
        self.assertEqual(self._rows(), {})

    def test_bulk_bootstrap_requires_empty_transaction_and_preserves_rollback_and_collisions(self):
        self.connection.execute("BEGIN")
        with index_module._SortedEntries((), integrity_error=IndexIntegrityError) as ordered:
            self.assertEqual(self._view().bootstrap(ordered), index_module.empty_descriptor(PROFILE))
        self.assertTrue(self.connection.in_transaction)
        self.assertEqual(self._rows(), {})
        self.connection.rollback()
        old = self._publish(self._entries("evidence.old", "retained"))
        committed = self._rows()
        entries = self._entries("evidence.new", "different bootstrap graph", revision=2)
        with index_module._SortedEntries(entries, integrity_error=IndexIntegrityError) as ordered:
            with self.assertRaises(IndexIntegrityError):
                self._view().bootstrap(ordered)
            self.assertFalse(self.connection.in_transaction)
            self.assertEqual(self._rows(), committed)
            self.connection.execute("BEGIN")
            with self.assertRaises(IndexIntegrityError):
                self._view(old).bootstrap(ordered)
            self.assertEqual(self._rows(), committed)
            self.connection.rollback()
            self.connection.execute("BEGIN")
            uncommitted = self._view().bootstrap(ordered)
            self.assertTrue(self.connection.in_transaction)
            self.assertNotEqual(self._rows(), committed)
            self.assertEqual(self._keys(uncommitted, "bootstrap"), (("evidence", "evidence.new", 2),))
            self.connection.rollback()
            self.assertEqual(self._rows(), committed)
            with self.assertRaisesRegex(IndexIntegrityError, "absent node"):
                self._view(uncommitted)

            # Rebuild against an exact digest occupied by different bytes. The
            # caller's rollback must discard partial child writes as well.
            self.connection.execute(
                "INSERT INTO owner_content_index_node VALUES (?, 'posting', '{}')",
                (uncommitted["root_digest"],),
            )
            self.connection.commit()
            before_collision = self._rows()
            self.connection.execute("BEGIN")
            with self.assertRaisesRegex(IndexIntegrityError, "existing content-addressed row differs"):
                self._view().bootstrap(ordered)
            self.assertTrue(self.connection.in_transaction)
            self.connection.rollback()
            self.assertEqual(self._rows(), before_collision)
        self.assertEqual(self._keys(old, "retained"), (("evidence", "evidence.old", 1),))

    def test_source_factored_sort_preserves_order_duplicates_qualifications_and_cleanup(self):
        entries = []
        for identity in ("evidence.\x00", "evidence.é", "evidence.😀"):
            for revision in (10, 2 ** 63 + 17, 2):
                entries.extend(index_module.entries_for_inventory(
                    project_id=PROJECT, mission_id=MISSION, revision_scope="retained_history",
                    variant="root", kind="evidence", owner_id=identity, revision=revision,
                    reference=f"evidence:{identity}@{revision}", payload_digest="a" * 64,
                    origin_commit=3, source_origin_commit=1,
                    metadata={"qualification": {"requires": ["positive scale", "scoped contour"], "excluded": False}},
                ))
        directory, posting = entries[0]
        first = (directory, replace(posting, metadata={"integer": 1, "zero": -0.0}))
        equal = (directory, replace(posting, metadata={"integer": True, "zero": 0}))
        entries[0] = first
        groups = [(entry,) for entry in reversed(entries)] + [(equal,)]
        for scope in ("retained_history", "current_at_cut"):
            for variant in ("root", "delegated"):
                groups.append(self._entries("evidence.qualified", "Straße abcde", scope=scope, variant=variant))
        groups.append(tuple(index_module.entries_for_presence(
            project_id=PROJECT, mission_id=MISSION, kind="context", owner_id="context.qualifications",
            reference="context:context.qualifications@1", payload_digest="c" * 64, origin_commit=1,
            document={"known_omissions": ["not a whole-Mission exclusion"]},
            metadata={"qualification": "omission is scoped, not a negative result"},
        )))
        # More than the bounded read cache; no corpus-sized source dictionary.
        groups.extend((entry,) for ordinal in range(70) for entry in index_module.entries_for_inventory(
            project_id=PROJECT, mission_id=MISSION, revision_scope="current_at_cut", variant="root",
            kind="evidence", owner_id=f"evidence.cache.{ordinal}", revision=1,
            reference=f"evidence:evidence.cache.{ordinal}@1", payload_digest="b" * 64, origin_commit=1,
        ))
        with index_module._SortedEntries(chain.from_iterable(groups), integrity_error=IndexIntegrityError) as baseline:
            expected = [(scope, item.key, item._canonical_bytes()) for scope, item in baseline.iter_entries()]
            expected_groups = list(baseline.groups())
        with _SourceFactoredSortedDiscriminator(iter(groups)) as candidate:
            scratch = Path(candidate._directory.name)
            self.assertEqual([(scope, item.key, item._canonical_bytes()) for scope, item in candidate.iter_entries()], expected)
            self.assertEqual(list(candidate.groups()), expected_groups)
            self.assertLessEqual(len(candidate._sources), 64)
        self.assertFalse(scratch.exists())

        def fail_group():
            yield (first,)
            raise RuntimeError("source stream interrupted")

        for bad_groups, error in (
            ([(first,), ((directory, replace(first[1], metadata={"integer": 2})),)], IndexIntegrityError),
            ([(first, equal)], IndexIntegrityError),  # Mixed source scalar types cannot be factored together.
            ([((directory, replace(posting, positions=(-1,))),)], ValueError),
            (fail_group(), RuntimeError),
        ):
            with self.subTest(error=error):
                paths = []
                connect = sqlite3.connect

                def capture_path(path):
                    paths.append(Path(path).parent)
                    return connect(path)

                with mock.patch.object(sqlite3, "connect", side_effect=capture_path):
                    with self.assertRaises(error):
                        with _SourceFactoredSortedDiscriminator(bad_groups):
                            self.fail("invalid source groups were accepted")
                self.assertTrue(paths)
                self.assertTrue(all(not path.exists() for path in paths))
        with mock.patch.object(hashlib, "sha256", return_value=mock.Mock(hexdigest=lambda: "0" * 64)):
            with self.assertRaisesRegex(IndexIntegrityError, "scratch source collision"):
                with _SourceFactoredSortedDiscriminator([(first,), (equal,)]):
                    self.fail("different source bodies shared a forced digest")

    def test_packed_factored_physical_cost_discriminator(self):
        """Small physical candidate comparison; no production-format selection."""
        def measure(action, *, ingestion=False):
            metrics = {"hash_calls": 0, "hash_bytes": 0, "object_selects": 0}
            original_hash = hashlib.sha256
            original_json = canonical_json_bytes
            original_posting = index_module.Posting._canonical_bytes
            original_validate = index_module._validate_posting_value
            if ingestion:
                metrics.update(canonical_json_calls=0, canonical_json_bytes=0,
                               posting_validations=0, full_posting_canonical_calls=0)

            def counted_hash(raw=b"", **kwargs):
                metrics["hash_calls"] += 1
                metrics["hash_bytes"] += len(raw)
                return original_hash(raw, **kwargs)

            def counted_json(value):
                raw = original_json(value)
                metrics["canonical_json_calls"] += 1
                metrics["canonical_json_bytes"] += len(raw)
                return raw

            def counted_posting(posting):
                metrics["full_posting_canonical_calls"] += 1
                return original_posting(posting)

            def counted_validation(*args):
                metrics["posting_validations"] += 1
                return original_validate(*args)

            def count_statement(statement):
                if (statement.upper().startswith("SELECT")
                        and ("owner_content_index_node" in statement or "packed_posting_experiment" in statement)):
                    metrics["object_selects"] += 1

            if not ingestion:
                self.connection.set_trace_callback(count_statement)
            try:
                with ExitStack() as patches:
                    patches.enter_context(mock.patch.object(hashlib, "sha256", new=counted_hash))
                    if ingestion:
                        patches.enter_context(mock.patch.object(index_module, "canonical_json_bytes", new=counted_json))
                        patches.enter_context(mock.patch(__name__ + ".canonical_json_bytes", new=counted_json))
                        patches.enter_context(mock.patch.object(index_module.Posting, "_canonical_bytes", new=counted_posting))
                        patches.enter_context(mock.patch.object(index_module, "_validate_posting_value", new=counted_validation))
                    started = time.perf_counter()
                    result = action()
                    metrics["elapsed_seconds"] = time.perf_counter() - started
            finally:
                if not ingestion:
                    self.connection.set_trace_callback(None)
            return result, metrics

        def project_fixture():
            groups = []
            field_payloads = set()
            projected_bytes = 0
            source_occurrences = 0
            for ordinal in range(12):
                for revision in (2, 10):
                    identity = f"evidence.physical.{ordinal:03}"
                    reference = f"evidence:{identity}@{revision}"
                    content = (
                        f"Scoped source {ordinal}, revision {revision}. "
                        + "The parent question survives; the conclusion requires the stated positive-rooted scale. " * 8
                        + "Straße preserves casefold matching. abc--bcd--cde is not abcde. qualifiedneedle."
                    )
                    fields = {"content": content, "id": reference, "title": f"Conditional lemma {ordinal}",
                              "relationships": '[{"kind":"context","identity":"parent","revision":2}]'}
                    payload_digest = hashlib.sha256(canonical_json_bytes(fields)).hexdigest()
                    source_occurrences += 1
                    field_payloads.update(value.encode("utf-8") for value in fields.values())
                    metadata = {"reference": {"kind": "evidence", "identity": identity,
                                              "revision": revision, "payload_sha256": payload_digest},
                                "selected_at_commit": revision, "retired_at_commit": None}
                    for scope in (("retained_history",) if revision == 2 else ("retained_history", "current_at_cut")):
                        for variant in ("root", "delegated"):
                            projected_bytes += sum(len(value.encode("utf-8")) for value in fields.values())
                            groups.append(tuple(index_module.entries_for_fields(
                                project_id=PROJECT, mission_id=MISSION, revision_scope=scope,
                                variant=variant, kind="evidence", owner_id=identity, revision=revision,
                                reference=reference, payload_digest=payload_digest, origin_commit=revision,
                                fields=fields, metadata=metadata,
                            )))
            return groups, field_payloads, projected_bytes, source_occurrences

        projected, projection = measure(project_fixture, ingestion=True)
        groups, field_payloads, projected_bytes, source_occurrences = projected
        entries = list(chain.from_iterable(groups))

        def ingest(ordered, *, factored=False):
            ordered.__enter__()
            database = ordered._database()
            row_bytes = database.execute(
                "SELECT COALESCE(SUM(length(CAST(directory_json AS BLOB))+length(CAST(key_json AS BLOB))"
                "+length(CAST(value_json AS BLOB))),0) FROM entries"
            ).fetchone()[0]
            source_count, source_bytes = (database.execute(
                "SELECT COUNT(*),COALESCE(SUM(length(CAST(body AS BLOB))),0) FROM source_values"
            ).fetchone() if factored else (0, 0))
            return {"encoded_entry_bytes": row_bytes, "encoded_source_bytes": source_bytes,
                    "source_records": source_count}

        def assert_relation(actual):
            # The expected stream comes from the independent source-derived
            # fixture entries, never from either stored representation.
            with index_module._SortedEntries(entries, integrity_error=IndexIntegrityError) as expected:
                for wanted, observed in zip_longest(expected.iter_entries(), actual):
                    self.assertIsNotNone(wanted)
                    self.assertIsNotNone(observed)
                    self.assertEqual((wanted[0], wanted[1].key, wanted[1].to_mapping()),
                                     (observed[0], observed[1].key, observed[1].to_mapping()))

        def build_sorted(ordered, builder, sort_metrics, *, factored=False):
            try:
                sizes, measured = measure(lambda: ingest(ordered, factored=factored), ingestion=True)
                sort_metrics.update(measured, **sizes)
                return builder(ordered)
            finally:
                ordered.__exit__()

        self.connection.execute("BEGIN")
        baseline_sort = {}
        descriptor, baseline_build = measure(lambda: build_sorted(
            index_module._SortedEntries(entries, integrity_error=IndexIntegrityError),
            self._view().bootstrap, baseline_sort,
        ))

        def audit_baseline():
            actual = self._view(descriptor)
            actual.verify_full()
            assert_relation(actual.iter_entries())

        _, baseline_audit = measure(audit_baseline)
        baseline_count, baseline_bytes = self.connection.execute(
            "SELECT COUNT(*),SUM(length(CAST(node_json AS BLOB))) FROM owner_content_index_node"
        ).fetchone()
        packed = _PackedPostingDiscriminator(self.connection)

        packed_sort = {}
        root, packed_build = measure(lambda: build_sorted(
            index_module._SortedEntries(entries, integrity_error=IndexIntegrityError), packed.build, packed_sort,
        ))
        _, packed_audit = measure(lambda: assert_relation(packed.iter_entries(root)))
        leaf, leaf_read = measure(lambda: packed.read_leaf(root, 0, 0))
        self.assertTrue(leaf)
        # Exact selected-leaf data must also agree with source derivation. This
        # locator measurement includes full manifest authentication, not a query.
        expected_leaf = {(directory, posting.key): posting.to_mapping() for directory, posting in entries}
        for directory, posting in leaf:
            self.assertEqual(posting.to_mapping(), expected_leaf[(directory, posting.key)])
        packed_count, packed_bytes, source_count, max_leaf_bytes = self.connection.execute(
            "SELECT COUNT(*),SUM(length(CAST(body AS BLOB))),SUM(kind='source'),"
            "MAX(CASE WHEN kind='leaf' THEN length(CAST(body AS BLOB)) ELSE 0 END) "
            "FROM packed_posting_experiment"
        ).fetchone()
        self.assertEqual(source_count, source_occurrences)
        # Same empty destination and same physical builder: isolate the input
        # staging change, not content-addressed reuse of the previous build.
        self.connection.execute("DELETE FROM packed_posting_experiment")
        factored_sort = {}
        factored_root, factored_build = measure(lambda: build_sorted(
            _SourceFactoredSortedDiscriminator(groups), packed.build, factored_sort, factored=True,
        ))
        self.assertEqual(factored_root, root)
        _, factored_audit = measure(lambda: assert_relation(packed.iter_entries(factored_root)))
        factored_leaf, factored_leaf_read = measure(lambda: packed.read_leaf(factored_root, 0, 0))
        self.assertEqual([(scope, posting.to_mapping()) for scope, posting in factored_leaf],
                         [(scope, posting.to_mapping()) for scope, posting in leaf])
        self.assertEqual(self.connection.execute(
            "SELECT COUNT(*),SUM(length(CAST(body AS BLOB))),SUM(kind='source'),"
            "MAX(CASE WHEN kind='leaf' THEN length(CAST(body AS BLOB)) ELSE 0 END) "
            "FROM packed_posting_experiment"
        ).fetchone(), (packed_count, packed_bytes, source_count, max_leaf_bytes))
        shared = {
            "source_occurrences": source_occurrences,
            "source_groups": len(groups),
            "authorized_projected_utf8_bytes": projected_bytes,
            "unique_field_payload_utf8_bytes": sum(map(len, field_payloads)),
            "logical_postings": len(entries),
            "directory_entries": len({directory for directory, _posting in entries}),
            "independent_relation_equal": 1,
            "substring_query_measured": 0, "incremental_update_measured": 0,
            "rss_measured": 0, "physical_io_measured": 0,
            **{"projection_" + key: value for key, value in projection.items()},
        }

        def result(variant, count, size, metadata, build, audit, sort, **extra):
            return {**shared, "variant": variant, "object_count": count,
                    "encoded_object_bytes": size, "metadata_object_count": metadata,
                    **{"build_" + key: value for key, value in build.items()},
                    **{"audit_" + key: value for key, value in audit.items()},
                    **{"sort_" + key: value for key, value in sort.items()}, **extra}

        print("CUMULATIVE_INDEX_LAYOUT_CONTROL=" + json.dumps({
            "measurements": [
                result(0, baseline_count, baseline_bytes, 0, baseline_build, baseline_audit, baseline_sort,
                       leaf_target_bytes=0, exact_leaf_read_available=0),
                result(1, packed_count, packed_bytes, source_count, packed_build, packed_audit, packed_sort,
                       leaf_target_bytes=packed.leaf_bytes, exact_leaf_read_available=1,
                       leaf_read_postings=len(leaf), max_leaf_encoded_bytes=max_leaf_bytes,
                       **{"leaf_read_" + key: value for key, value in leaf_read.items()}),
                result(2, packed_count, packed_bytes, source_count, factored_build, factored_audit, factored_sort,
                       leaf_target_bytes=packed.leaf_bytes, exact_leaf_read_available=1,
                       leaf_read_postings=len(factored_leaf), max_leaf_encoded_bytes=max_leaf_bytes,
                       **{"leaf_read_" + key: value for key, value in factored_leaf_read.items()}),
            ],
            "limits": [
                "Variant 0 is the current AVL codec; variants 1 and 2 use identical test-only packed/factored objects with ordinary versus source-grouped factored scratch sorting.",
                "Build time includes sorting, physical construction and scratch cleanup in all variants; sort is a nested phase, not additional elapsed time.",
                "Projection is measured once, shared by all variants, and includes synthetic fixture setup; it is outside build time and retains entries_for_fields repeated full metadata encoding/validation.",
                "Factored scratch reduces full-posting JSON encoding/storage, not per-posting validation or metadata comparisons; pre-grouped fixture sources do not prove arbitrary-history grouping cost.",
                "Sort encoded bytes count JSON payload only, excluding tuple-sort keys and SQLite indexes/pages; no RSS or physical IO measurement is implied.",
                "Instrumentation changed from the earlier comparison; compare variants within this run, not elapsed-time regressions across old and new runs.",
                "Independent equality covers logical postings from synthetic projected fields, not real source custody.",
                "The candidate authenticates a whole fixture directory manifest; it is not a production range index.",
                "Leaf target bytes budget entry payload only; max_leaf_encoded_bytes includes the authenticated envelope.",
                "Baseline audit has two graph traversals; candidate fuses authentication with relation iteration, so audit differences are not packing alone.",
                "Exact leaf-read work includes manifest and source authentication; substring queries and updates are unmeasured.",
                "Encoded JSON bytes exclude SQLite pages/indexes, scratch files, RSS and physical IO.",
                "Hash instrumentation, assertions and an uncontrolled single-run cache/order affect elapsed time; no retained-scale acceptance or format selection is implied.",
            ],
        }, sort_keys=True), flush=True)
        self.connection.rollback()

    def test_packed_range_lookup_and_source_replacement_discriminator(self):
        """Small growing range/update experiment, not production design."""
        def source(ordinal, revision, content, scopes=("retained_history", "current_at_cut")):
            return [
                (scope, replace(posting, metadata={
                    "qualification": {"requires": ["positive-rooted scale", "scoped contour"],
                                      "does_not_exclude": "the parent program"},
                    "selected_at_commit": revision,
                }))
                for selected in scopes for variant in ("root", "delegated")
                for scope, posting in self._entries(
                    f"evidence.range.{ordinal:03}", content, revision=revision,
                    scope=selected, variant=variant,
                )
            ]

        texts = [f"abcde Straße; qualified positive-rooted scale; owner {ordinal}." for ordinal in range(8)]
        entries = [item for ordinal, content in enumerate(texts) for item in source(ordinal, 1, content)]
        removals = source(3, 1, texts[3], ("current_at_cut",))
        changed_text = texts[3] + " New bounded qzx scale."
        additions = source(3, 2, changed_text)
        before = {(scope, posting.key): posting for scope, posting in entries}
        after = dict(before)
        for scope, posting in removals:
            del after[(scope, posting.key)]
        after.update({(scope, posting.key): posting for scope, posting in additions})
        packed = _PackedPostingDiscriminator(self.connection, leaf_bytes=2048)
        ranges = _MultiwayRangeDiscriminator(packed)
        shared_positions = _MultiwayRangeDiscriminator(packed, position_mode="shared")
        with index_module._SortedEntries(entries, integrity_error=IndexIntegrityError) as ordered:
            control_root = packed.build(ordered)
            range_root = ranges.build(ordered)
            shared_root = shared_positions.build(ordered)
        self.connection.commit()

        def assert_relation(actual, expected):
            wanted = [(scope, key, posting._canonical_bytes()) for (scope, key), posting in sorted(expected.items())]
            observed = [(scope, posting.key, posting._canonical_bytes()) for scope, posting in actual]
            self.assertEqual(observed, wanted)

        assert_relation(packed.iter_entries(control_root), before)
        assert_relation(ranges.iter_entries(range_root), before)
        assert_relation(shared_positions.iter_entries(shared_root), before)
        old_source = {scope: posting for scope, posting in source(3, 1, texts[3])}
        new_source = {scope: posting for scope, posting in additions}
        common = old_source.keys() & new_source.keys()
        census = {
            "delta_old_memberships": len(old_source), "delta_new_memberships": len(new_source),
            "delta_added_grams": len(new_source.keys() - old_source.keys()),
            "delta_removed_grams": len(old_source.keys() - new_source.keys()),
            "delta_common_revision_rekeys": sum(old_source[key].key != new_source[key].key for key in common),
            "delta_common_source_binding_changed": sum(
                any(getattr(old_source[key], name) != getattr(new_source[key], name)
                    for name in _SourceFactoredSortedDiscriminator._SOURCE_FIELDS) for key in common),
            "delta_common_positions_equal": sum(old_source[key].positions == new_source[key].positions for key in common),
            "delta_common_positions_changed": sum(old_source[key].positions != new_source[key].positions for key in common),
            "delta_common_length_only": sum(old_source[key].positions == new_source[key].positions
                                             and old_source[key].field_length != new_source[key].field_length for key in common),
            "delta_common_source_only": sum(old_source[key].positions == new_source[key].positions
                                             and old_source[key].field_length == new_source[key].field_length
                                             and old_source[key]._canonical_bytes() != new_source[key]._canonical_bytes()
                                             for key in common),
        }
        self.assertEqual(census["delta_old_memberships"] + census["delta_added_grams"] - census["delta_removed_grams"],
                         census["delta_new_memberships"])
        self.assertEqual(census["delta_common_positions_equal"] + census["delta_common_positions_changed"], len(common))

        def control_postings(root, directory, after_key=None):
            return packed.postings(root, directory, after_key)

        def control_posting(root, directory, key):
            return packed.posting(root, directory, key)

        def totals():
            return _layout_totals(self.connection)

        def measure(action, *, classify=False, selected=ranges):
            return _measure_layout(self, packed, selected, action, classify=classify)

        directory = self._prefix(scope="current_at_cut") + ("abc",)
        absent_directory = index_module.lexical_directory_key(
            PROJECT, MISSION, "current_at_cut", "root", "mission", "content", "zzz",
        )
        key = ("evidence", "evidence.range.003", 1)
        unchanged_key = ("evidence", "evidence.range.005", 1)
        rows = []
        for variant in (0, 1, 2):
            experiment = shared_positions if variant == 2 else ranges
            root = (control_root, range_root, shared_root)[variant]
            point = control_posting if variant == 0 else experiment.posting
            ordered_read = control_postings if variant == 0 else experiment.postings
            row = {"variant": variant, "initial_logical_postings": len(before),
                   "final_logical_postings": len(after), "removed_postings": len(removals),
                   "added_postings": len(additions), "source_before_utf8_bytes": len(texts[3].encode()),
                   "source_after_utf8_bytes": len(changed_text.encode()), "independent_relation_equal": 1,
                   "old_root_equal": 1, "rss_measured": 0, "physical_io_measured": 0, **census}
            for phase, selected_directory, selected_key in (
                ("point", directory, key),
                ("absent_directory", absent_directory, key),
                ("absent_before", directory, ("evidence", "evidence.range.000", 0)),
                ("absent_after", directory, ("evidence", "zzzz", 2 ** 63 + 17)),
            ):
                value, metrics = measure(lambda: point(root, selected_directory, selected_key), selected=experiment)
                self.assertEqual(None if value is None else value._canonical_bytes(),
                                 before[(directory, key)]._canonical_bytes() if phase == "point" else None)
                row.update({phase + "_" + name: number for name, number in metrics.items()})
            successors, metrics = measure(lambda: tuple(ordered_read(root, directory, key)), selected=experiment)
            self.assertEqual([posting.key for posting in successors],
                             [found_key for found_scope, found_key in sorted(before) if found_scope == directory and found_key > key])
            row.update({"successor_" + name: number for name, number in metrics.items()})
            self.connection.execute("SAVEPOINT replacement")
            try:
                def update():
                    if variant:
                        return experiment.replace_source(root, removals, additions)
                    return packed.replace_source(root, removals, additions)

                changed_root, metrics = measure(update, classify=True, selected=experiment)
                self.assertGreater(metrics["attribution"]["page_auth"]["loads"], 0)
                if not variant:
                    self.assertGreater(metrics["attribution"]["source_auth"]["loads"], 0)
                row.update({"update_" + name: number for name, number in metrics.items()})
                iterate = packed.iter_entries if variant == 0 else experiment.iter_entries
                _, metrics = measure(lambda: assert_relation(iterate(changed_root), after), selected=experiment)
                row.update({"audit_" + name: number for name, number in metrics.items()})
                assert_relation(iterate(root), before)
                self.assertEqual(point(changed_root, directory, unchanged_key)._canonical_bytes(),
                                 before[(directory, unchanged_key)]._canonical_bytes())
                self.assertIsNone(point(changed_root, directory, key))
                self.assertIsNotNone(point(changed_root, directory, (key[0], key[1], 2)))
                retained = self._prefix(scope="retained_history") + ("abc",)
                self.assertIsNotNone(point(changed_root, retained, key))
                if variant == 2:
                    # This is storage reuse, not a warm-query cache hit. The
                    # same digest is bound by different qualified revisions.
                    reused, changed, length_only = set(), set(), 0
                    with experiment._operation():
                        for selected_scope in common:
                            old_posting, new_posting = old_source[selected_scope], new_source[selected_scope]
                            old_value = experiment._get(experiment._get(root, (), selected_scope), selected_scope, old_posting.key)
                            new_value = experiment._get(experiment._get(changed_root, (), selected_scope), selected_scope, new_posting.key)
                            self.assertNotEqual(old_value["source"], new_value["source"])
                            if old_posting.positions == new_posting.positions:
                                self.assertEqual(old_value["position_vector"], new_value["position_vector"])
                                reused.add(new_value["position_vector"])
                                length_only += old_posting.field_length != new_posting.field_length
                            else:
                                self.assertNotEqual(old_value["position_vector"], new_value["position_vector"])
                                changed.add(new_value["position_vector"])
                    self.assertGreater(length_only, 0)
                    self.assertTrue(reused)
                    self.assertTrue(changed)
                    row["position_sharing"] = {"reused_unique_vectors_in_common_memberships": len(reused),
                        "changed_unique_vectors_in_common_memberships": len(changed),
                        "length_only_memberships_reusing_vector": length_only,
                        "stored_vector_reuse_verified": 1}
            finally:
                self.connection.execute("ROLLBACK TO replacement")
                self.connection.execute("RELEASE replacement")
            rows.append(row)

        # Sharing-specific checks do not alter either baseline's timed delta.
        # Reuse the same owners/qualifications for equal-length and offset edits.
        self.connection.execute("SAVEPOINT vector_revisions")
        try:
            sequence, expected, previous_text, previous_revision = shared_root, dict(before), texts[3], 1
            historical = [(shared_root, dict(before))]
            for next_revision, next_text in ((2, texts[3].replace("abcde", "abcdf", 1)),
                                             (3, "xx " + texts[3].replace("abcde", "abcdf", 1))):
                if next_revision == 2:
                    self.assertEqual(len(next_text), len(previous_text))
                removed = source(3, previous_revision, previous_text, ("current_at_cut",))
                added = source(3, next_revision, next_text)
                sequence = shared_positions.replace_source(sequence, removed, added)
                for scope, posting in removed:
                    del expected[(scope, posting.key)]
                expected.update({(scope, posting.key): posting for scope, posting in added})
                historical.append((sequence, dict(expected)))
                result, more = _LayoutSearchDiscriminator(shared_positions, sequence).page(
                    directory[:-1], "abcdf", 3)
                self.assertEqual([posting.key for posting in result], [(key[0], key[1], next_revision)])
                self.assertFalse(more)
                previous_text, previous_revision = next_text, next_revision
            for saved, wanted in historical:
                assert_relation(shared_positions.iter_entries(saved), wanted)
        finally:
            self.connection.execute("ROLLBACK TO vector_revisions")
            self.connection.execute("RELEASE vector_revisions")

        vector_pages = _MultiwayRangeDiscriminator(packed, position_mode="shared")
        vector_entries = [(scope, posting) for (scope, _key), posting in sorted(before.items()) if scope == directory]
        with index_module._SortedEntries(vector_entries, integrity_error=IndexIntegrityError) as ordered:
            vector_page_root = vector_pages.build(ordered)
        vector_view = _LayoutSearchDiscriminator(vector_pages, vector_page_root)
        vector_expected = [posting.key for _scope, posting in vector_entries]

        def vector_closed():
            self.assertEqual((vector_pages._depth, vector_pages._cache, vector_pages._pending, vector_pages._cache_bytes),
                             (0, {}, {}, 0))

        with vector_pages._operation():
            vector_subtree = vector_pages._get(vector_page_root, (), directory)
            vector_values = [vector_pages._get(vector_subtree, directory, found) for found in vector_expected]
        vector_digests = {value["position_vector"] for value in vector_values}
        self.assertEqual(len(vector_digests), 1)  # All eight "abc" offsets equal zero.
        vector_digest = next(iter(vector_digests))
        cursor, observed, vector_query_costs = None, [], []
        for ordinal in range(3):
            (page, more), metrics = measure(
                lambda: vector_view.page(directory[:-1], "abc", 3, after=cursor), selected=vector_pages)
            observed.extend(posting.key for posting in page)
            vector_query_costs.append({"page_ordinal": ordinal, "returned_items": len(page), **metrics})
            self.assertEqual(metrics["attribution"]["vector_auth"]["loads"], 1)
            self.assertEqual(metrics["attribution"]["vector_auth"]["unique_objects"], 1)
            self.assertEqual(metrics["attribution"]["vector_auth"]["repeated_loads"], 0)
            self.assertEqual((metrics["new_objects"], metrics["new_encoded_bytes"]), (0, 0))
            vector_closed()
            self.assertEqual(more, ordinal < 2)
            cursor = page[-1].key
        self.assertEqual(observed, vector_expected)
        iterator = vector_view.search_field(directory[:-1], "abc")
        try:
            returned = next(iterator)
            self.assertGreater(vector_pages._depth, 0)
            returned.metadata["qualification"]["requires"].append("caller mutation")
        finally:
            iterator.close()
        vector_closed()
        self.assertEqual(vector_pages.posting(vector_page_root, directory, vector_expected[0])._canonical_bytes(),
                         before[(directory, vector_expected[0])]._canonical_bytes())
        for defect in ("missing", "corrupt"):
            vector_view.page(directory[:-1], "abc", 3)
            vector_closed()
            self.connection.execute("SAVEPOINT vector_request_fault")
            try:
                if defect == "missing":
                    self.connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (vector_digest,))
                else:
                    self.connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (vector_digest,))
                with self.assertRaises(IndexIntegrityError):
                    vector_view.page(directory[:-1], "abc", 3)
                vector_closed()
            finally:
                self.connection.execute("ROLLBACK TO vector_request_fault")
                self.connection.execute("RELEASE vector_request_fault")

        for defect in ("outer_shape", "payload_shape", "field_bound"):
            self.connection.execute("SAVEPOINT vector_shape_fault")
            try:
                bad_value = dict(vector_values[0])
                if defect == "field_bound":
                    bad_value["field_length"] = 2  # The authenticated gram has width three.
                else:
                    payload = {"positions": [0]}
                    extra = {"unexpected": True} if defect == "outer_shape" else {}
                    if defect == "payload_shape":
                        payload["unexpected"] = True
                    bad_value["position_vector"] = packed._store(
                        "range-position-vector", value={"inline": payload}, **extra)
                with vector_pages._operation():
                    bad_subtree = vector_pages._tree(directory, [(vector_expected[0], bad_value)])
                    bad_root = vector_pages._commit(vector_pages._tree((), [(directory, bad_subtree)]))
                with self.assertRaises(ValueError):
                    _LayoutSearchDiscriminator(vector_pages, bad_root).page(directory[:-1], "abc", 3)
                vector_closed()
            finally:
                self.connection.execute("ROLLBACK TO vector_shape_fault")
                self.connection.execute("RELEASE vector_shape_fault")
        assert_relation(vector_pages.iter_entries(vector_page_root),
                        {(scope, posting.key): posting for scope, posting in vector_entries})
        rows[2]["position_sharing"].update(
            equal_length_and_offset_relations_verified=1, vector_missing_tamper_rejected=1,
            vector_shape_and_field_bound_rejected=1, next_page_vector_reauthentication_verified=1,
            partial_close_failure_cleanup_verified=1, query_page_costs=vector_query_costs,
        )

        # One-directory fixture makes within-page reuse independently visible
        # without relying on the larger graph's eviction pattern or timing.
        page_ranges = _MultiwayRangeDiscriminator(packed)
        page_entries = [(scope, posting) for (scope, _key), posting in sorted(before.items()) if scope == directory]
        with index_module._SortedEntries(page_entries, integrity_error=IndexIntegrityError) as ordered:
            page_root = page_ranges.build(ordered)
        page_view = _LayoutSearchDiscriminator(page_ranges, page_root)
        page_prefix = directory[:-1]
        page_expected = [posting.key for _scope, posting in page_entries]

        def page_closed():
            self.assertEqual((page_ranges._depth, page_ranges._cache, page_ranges._pending), (0, {}, {}))
            self.assertEqual(page_ranges._cache_bytes, 0)

        initial_page_totals = totals()
        query_page_costs = []
        with mock.patch.object(packed, "_load_record", wraps=packed._load_record) as load:
            (first, more), metrics = measure(lambda: page_view.page(page_prefix, "abc", 3), selected=page_ranges)
            query_page_costs.append({"page_ordinal": 1, "returned_items": len(first), **metrics})
            self.assertEqual([posting.key for posting in first], page_expected[:3])
            self.assertTrue(more)
            page_closed()
            self.assertEqual(sum(call.args[0] == page_root["digest"] for call in load.call_args_list), 1)
            (second, more), metrics = measure(
                lambda: page_view.page(page_prefix, "abc", 3, after=first[-1].key), selected=page_ranges)
            query_page_costs.append({"page_ordinal": 2, "returned_items": len(second), **metrics})
            self.assertEqual([posting.key for posting in second], page_expected[3:6])
            self.assertTrue(more)
            page_closed()
            self.assertEqual(sum(call.args[0] == page_root["digest"] for call in load.call_args_list), 2)
        (last, more), metrics = measure(
            lambda: page_view.page(page_prefix, "abc", 3, after=second[-1].key), selected=page_ranges)
        query_page_costs.append({"page_ordinal": 3, "returned_items": len(last), **metrics})
        self.assertEqual([posting.key for posting in last], page_expected[6:])
        self.assertFalse(more)
        page_closed()
        for costs in query_page_costs:
            self.assertEqual((costs["new_objects"], costs["new_encoded_bytes"]), (0, 0))

        iterator = page_view.search_field(page_prefix, "abc")
        try:
            self.assertEqual(next(iterator).key, page_expected[0])
            self.assertGreater(page_ranges._depth, 0)
            self.assertTrue(page_ranges._cache)
            with self.assertRaisesRegex(IndexIntegrityError, "active operation"):
                page_view.page(page_prefix, "abc", 3)
            self.assertGreater(page_ranges._depth, 0)
        finally:
            iterator.close()
        page_closed()
        with self.assertRaisesRegex(ValueError, "empty lexical query"):
            page_view.page(page_prefix, "", 3)
        page_closed()
        with mock.patch.object(page_ranges, "_posting", side_effect=IndexIntegrityError("injected decode failure")):
            with self.assertRaisesRegex(IndexIntegrityError, "injected decode failure"):
                page_view.page(page_prefix, "abc", 3)
        page_closed()

        source_value = page_ranges._get(page_ranges._get(page_root, (), directory), directory, page_expected[0])
        for damaged_digest in (page_root["digest"], source_value["source"]):
            # Prime a successful request, then require the next one to read and
            # authenticate again instead of trusting cached page/source bodies.
            page_view.page(page_prefix, "abc", 3)
            page_closed()
            self.connection.execute("SAVEPOINT page_request_tamper")
            try:
                self.connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (damaged_digest,))
                with self.assertRaises(IndexIntegrityError):
                    page_view.page(page_prefix, "abc", 3)
                page_closed()
            finally:
                self.connection.execute("ROLLBACK TO page_request_tamper")
                self.connection.execute("RELEASE page_request_tamper")
        self.assertEqual([posting.key for posting in page_view.search_field(page_prefix, "abc")], page_expected)
        page_closed()
        self.assertEqual(totals(), initial_page_totals)

        # Independently spell the existing default envelopes: cache state must
        # not enter stored bytes, descriptors or the authenticated hash domain.
        legacy_posting = page_entries[0][1]
        legacy_source = {name: legacy_posting.to_mapping()[name]
                         for name in _SourceFactoredSortedDiscriminator._SOURCE_FIELDS}
        self.assertLessEqual(len(canonical_json_bytes(legacy_source)), page_ranges.page_bytes // 3)
        legacy_source_body = {"domain": packed._DOMAIN, "profile": PROFILE, "kind": "range-source",
                              "value": {"inline": legacy_source}}
        legacy_source_raw = canonical_json_bytes(legacy_source_body)
        legacy_source_digest = hashlib.sha256(legacy_source_raw).hexdigest()

        def legacy_single_cell(scope, key, value):
            items = [{"key": list(key), "value": {"inline": value}}]
            summary = {"kind": "range-cell", "count": 1, "first": list(key), "last": list(key),
                       "height": 0, "used_bytes": len(canonical_json_bytes(items))}
            raw = canonical_json_bytes({"domain": packed._DOMAIN, "profile": PROFILE,
                                        **summary, "scope": list(scope), "entries": items})
            return {"digest": hashlib.sha256(raw).hexdigest(), **summary}, raw

        legacy_cell, legacy_cell_raw = legacy_single_cell(directory, legacy_posting.key, {
            "source": legacy_source_digest, "positions": list(legacy_posting.positions),
            "field_length": legacy_posting.field_length,
        })
        legacy_root, legacy_root_raw = legacy_single_cell((), directory, legacy_cell)
        with index_module._SortedEntries([page_entries[0]], integrity_error=IndexIntegrityError) as ordered:
            self.assertEqual(page_ranges.build(ordered), legacy_root)
        for digest, raw in ((legacy_source_digest, legacy_source_raw),
                            (legacy_cell["digest"], legacy_cell_raw), (legacy_root["digest"], legacy_root_raw)):
            self.assertEqual(self.connection.execute(
                "SELECT body FROM packed_posting_experiment WHERE digest=?", (digest,),
            ).fetchone()[0].encode("utf-8"), raw)

        # Missing/corrupt routed posting cells cannot masquerade as absence.
        subtree = ranges._get(range_root, (), directory)
        routed = subtree
        while routed["kind"] != "range-cell":
            body = ranges._node(routed, directory)
            routed = body["children"][ranges._route(body["children"], key)]
        for defect in ("missing", "corrupt"):
            self.connection.execute("SAVEPOINT broken_page")
            try:
                if defect == "missing":
                    self.connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (routed["digest"],))
                else:
                    self.connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (routed["digest"],))
                with self.assertRaises(IndexIntegrityError):
                    ranges.posting(range_root, directory, key)
            finally:
                self.connection.execute("ROLLBACK TO broken_page")
                self.connection.execute("RELEASE broken_page")
        control_directory = next(item for item in packed._manifest(control_root)["directories"]
                                 if tuple(item["key"]) == directory)
        control_leaf = control_directory["leaves"][0]["digest"]
        for defect in ("missing", "corrupt"):
            self.connection.execute("SAVEPOINT broken_control_page")
            try:
                if defect == "missing":
                    self.connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (control_leaf,))
                else:
                    self.connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (control_leaf,))
                with self.assertRaises(IndexIntegrityError):
                    packed.replace_source(control_root, removals, additions)
            finally:
                self.connection.execute("ROLLBACK TO broken_control_page")
                self.connection.execute("RELEASE broken_control_page")
        for defect in ("count", "fence"):
            body = dict(ranges._node(range_root, ()))
            if defect == "count":
                body["count"] += 1
            else:
                body["children"][1]["first"] = body["children"][0]["last"]
                body["used_bytes"] = len(canonical_json_bytes(body["children"]))
            damaged = {**range_root, "count": body["count"], "used_bytes": body["used_bytes"], "digest": packed._store("range-branch", **{
                name: value for name, value in body.items() if name not in {"domain", "profile", "kind"}
            })}
            with self.assertRaises(IndexIntegrityError):
                ranges.posting(damaged, absent_directory, key)
        bad_removals = [(scope, replace(posting, metadata={"qualification": "incorrect preimage"}))
                        for scope, posting in removals]
        unchanged_totals = totals()
        for experiment, original in ((packed, control_root), (ranges, range_root), (shared_positions, shared_root)):
            with self.assertRaisesRegex(IndexIntegrityError, "preimage"):
                experiment.replace_source(original, bad_removals, additions)
            self.assertEqual(totals(), unchanged_totals)
            assert_relation(experiment.iter_entries(original), before)

        # Small selected-directory growth fixture, outside timed source update:
        # force page/root splits, partial sibling repair, root collapse, and
        # exact overflow of both positions and recognition-critical metadata.
        growth = _MultiwayRangeDiscriminator(packed, page_bytes=1024)
        growth_scope = self._prefix(scope="retained_history") + ("a",)
        growth_entries = []
        for ordinal in range(96):
            content = "a" * (2048 if ordinal == 31 else 1)
            qualification = "positive scale; preserve Σ and the parent program. " * (120 if ordinal == 31 else 1)
            growth_entries.extend((scope, replace(posting, metadata={"qualification": qualification}))
                                  for scope, posting in self._entries(
                                      f"evidence.growth.{ordinal // 3:03}", content,
                                      revision=(10, 2 ** 63 + 17, 2)[ordinal % 3], scope="retained_history",
                                  )
                                  if scope == growth_scope)
        expected_growth = {posting.key: posting for _scope, posting in growth_entries}

        def growth_relation(root):
            with growth._operation():
                return [(key, growth._posting(growth_scope, key, value)._canonical_bytes())
                        for key, value in growth._items(root, growth_scope)]

        def leaf_count(root):
            with growth._operation():
                def visit(page):
                    body = growth._node(page, growth_scope)
                    return 1 if page["kind"] == "range-cell" else sum(visit(child) for child in body["children"])
                return visit(root)

        first_posting = growth_entries[0][1]
        with growth._operation():
            initial = growth._commit(growth._tree(growth_scope, [(first_posting.key, growth._factor(first_posting.to_mapping()))]))
        with growth._operation():
            delta = {posting.key: (None, growth._factor(posting.to_mapping())) for _scope, posting in growth_entries[1:]}
            expanded = growth._commit(growth._finish(growth_scope, growth._update(initial, growth_scope, delta)))
        self.assertGreaterEqual(expanded["height"], 2)
        self.assertEqual(growth_relation(expanded), [(key, posting._canonical_bytes()) for key, posting in sorted(expected_growth.items())])
        self.assertEqual(growth_relation(initial), [(first_posting.key, first_posting._canonical_bytes())])

        def growth_closed():
            self.assertEqual((growth._cache, growth._pending, growth._depth, growth._cache_bytes), ({}, {}, 0, 0))

        root_cache_key = ("object", expanded["digest"], expanded["kind"])
        persisted_bytes = self.connection.execute(
            "SELECT length(CAST(body AS BLOB)) FROM packed_posting_experiment WHERE digest=?",
            (expanded["digest"],)).fetchone()[0]
        # Cache accounting must reuse the exact canonical bytes authenticated by
        # the one read primitive. It must not serialize that body a second time.
        with mock.patch.object(sys.modules[__name__], "_native_json_bytes", wraps=_native_json_bytes) as encoded, growth._operation():
            loaded = growth._object(expanded["digest"], expanded["kind"])
            self.assertEqual(encoded.call_count, 1)
            self.assertIs(growth._object(expanded["digest"], expanded["kind"]), loaded)
            self.assertEqual(encoded.call_count, 1)
            self.assertIs(type(loaded.body), dict)
            self.assertTrue(loaded.native_json)
            self.assertEqual(loaded.cache_size, persisted_bytes + growth._VALIDATION_FLAG_BYTES)
            self.assertEqual(growth._cache_bytes, loaded.cache_size)
        growth_closed()
        self.assertEqual(packed._load(expanded["digest"], expanded["kind"]), loaded.body)
        with growth._operation():
            staged = growth._write("range-source", value={"inline": {"qualification": "Straße Σ"}})
            body, raw, _references = growth._pending[staged]
            with mock.patch.object(sys.modules[__name__], "canonical_json_bytes",
                    side_effect=AssertionError("staged body was serialized again for cache accounting")):
                staged_record = growth._object(staged, "range-source")
                self.assertIs(staged_record.body, body)
                self.assertFalse(staged_record.native_json)
                self.assertEqual(staged_record.cache_size, len(raw) + growth._VALIDATION_FLAG_BYTES)
                self.assertEqual(growth._cache_bytes, staged_record.cache_size)
                with self.assertRaisesRegex(IndexIntegrityError, "staged kind differs"):
                    growth._object(staged, "range-cell")
        growth_closed()
        with mock.patch.object(packed, "_load_record", wraps=packed._load_record) as load, growth._operation():
            body = growth._node(expanded, growth_scope, children=False)
            record = growth._cache[root_cache_key][0]
            self.assertTrue(record.basic)
            self.assertFalse(record.children)
            self.assertEqual(len(growth._cache), 1)
            self.assertEqual(load.call_count, 1)
            self.assertGreater(len(body["children"]), 1)
            growth._node(expanded, growth_scope)
            self.assertTrue(record.children)
            self.assertIs(growth._cache[root_cache_key][0], record)
            self.assertEqual(load.call_count, 1 + len(body["children"]))
            growth._node(expanded, growth_scope, children=False)
            growth._node(expanded, growth_scope)
            self.assertEqual(load.call_count, 1 + len(body["children"]))
            self.assertTrue(all(key[0] == "object" for key in growth._cache))
            self.assertEqual(len(growth._cache), 1 + len(body["children"]))
            for name, value in (("count", expanded["count"] + 1), ("count", True),
                                ("height", expanded["height"] + 1), ("used_bytes", expanded["used_bytes"] + 1),
                                ("first", list(expanded["last"])), ("last", tuple(expanded["last"]))):
                with self.subTest(warm_summary=name, replacement_type=type(value).__name__):
                    with self.assertRaises(IndexIntegrityError):
                        growth._node({**expanded, name: value}, growth_scope)
            with self.assertRaises(IndexIntegrityError):
                growth._node(expanded, growth_scope[:-1] + ("b",))
            self.assertTrue(record.children)
            self.assertEqual(growth._cache_bytes, sum(size for _value, size in growth._cache.values()))
        growth_closed()

        # Basic validation does not authenticate the child bodies. A later
        # routed read must reject an UNROUTED immediate child that is missing
        # or corrupt, even though the parent is already in the same cache.
        unrouted_child = body["children"][-1]
        self.assertEqual(growth._route(body["children"], tuple(expanded["first"])), 0)
        for defect in ("missing", "corrupt"):
            self.connection.execute("SAVEPOINT cache_child_fault")
            try:
                with growth._operation():
                    growth._node(expanded, growth_scope, children=False)
                    record = growth._cache[root_cache_key][0]
                    self.assertFalse(record.children)
                    if defect == "missing":
                        self.connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (unrouted_child["digest"],))
                    else:
                        self.connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (unrouted_child["digest"],))
                    with self.assertRaises(IndexIntegrityError):
                        growth._get(expanded, growth_scope, tuple(expanded["first"]))
                    self.assertFalse(record.children)
                growth_closed()
            finally:
                self.connection.execute("ROLLBACK TO cache_child_fault")
                self.connection.execute("RELEASE cache_child_fault")

        # The existing 96-posting/oversized-value graph exceeds 128 distinct
        # authenticated objects. Eviction must discard proof flags as well as
        # the body; retaining them elsewhere would be another unbounded cache.
        with mock.patch.object(packed, "_load_record", wraps=packed._load_record) as load, growth._operation():
            growth._node(expanded, growth_scope, children=False)
            prior = growth._cache[root_cache_key][0]
            for item_key, value in growth._items(expanded, growth_scope):
                self.assertEqual(growth._posting(growth_scope, item_key, value)._canonical_bytes(),
                                 expected_growth[item_key]._canonical_bytes())
            self.assertTrue(prior.children)
            self.assertEqual(len(growth._cache), growth.cache_items_limit)
            self.assertNotIn(root_cache_key, growth._cache)
            reloaded = growth._object(expanded["digest"], expanded["kind"])
            self.assertIsNot(reloaded, prior)
            self.assertFalse(reloaded.basic)
            self.assertFalse(reloaded.children)
            growth._node(expanded, growth_scope)
            self.assertTrue(reloaded.basic and reloaded.children)
            pressure_loads = load.call_count
            pressure_unique = len({call.args[0] for call in load.call_args_list})
            self.assertGreater(pressure_unique, growth.cache_items_limit)
            self.assertEqual(sum(call.args[0] == expanded["digest"] for call in load.call_args_list), 2)
            self.assertEqual(growth._cache_bytes, sum(size for _value, size in growth._cache.values()))
        growth_closed()

        # Counters restart for each query PAGE, so a later cold request is not
        # misreported as a redundant load within the preceding page. Reuse the
        # same growth tree, including the existing oversized position vector.
        with growth._operation():
            growth_query_root = growth._commit(growth._tree((), [(growth_scope, expanded)]))
        growth_view = _LayoutSearchDiscriminator(growth, growth_query_root)
        growth_keys = sorted(expected_growth)
        large_key = next(key for key, posting in expected_growth.items() if len(posting.positions) == 2048)
        growth_query_page_costs = []
        for ordinal, after_rank in enumerate((-1, growth_keys.index(large_key) - 1, len(growth_keys) - 4), 1):
            cursor = None if after_rank < 0 else growth_keys[after_rank]
            (page, more), costs = measure(
                lambda: growth_view.page(growth_scope[:-1], "a", 3, after=cursor), selected=growth)
            selected_keys = growth_keys[after_rank + 1:after_rank + 4]
            self.assertEqual([item.key for item in page], selected_keys)
            self.assertEqual([item._canonical_bytes() for item in page],
                             [expected_growth[item_key]._canonical_bytes() for item_key in selected_keys])
            self.assertEqual(more, after_rank + 4 < len(growth_keys))
            self.assertEqual((costs["new_objects"], costs["new_encoded_bytes"]), (0, 0))
            growth_query_page_costs.append({"page_ordinal": ordinal, "first_rank": after_rank + 1,
                                           "returned_items": len(page), **costs})
            growth_closed()

        # Isolate incidental sibling normalization from a real retained
        # revision addition. Each case starts at this SAME immutable tree;
        # retained originals are never relabelled as replaceable current heads.
        # Observe the existing calls, without copying/changing the algorithm.
        def rebalance_case(posting, replacement):
            touched, changed_operands, pair_outputs = set(), set(), {}
            pairs = {"repacked_pairs": 0, "touched_pairs": 0, "untouched_pairs": 0,
                     "changed_operand_pairs": 0, "unchanged_operand_pairs": 0}
            frames, node_depth, pack_depth = [], 0, 0
            original_update, original_rebalance = growth._update, growth._rebalance
            original_node, original_pack = growth._node, growth._pack

            def observed_update(root, scope, changes):
                if changes:
                    touched.add(root["digest"])
                result = original_update(root, scope, changes)
                if changes:
                    touched.update(page["digest"] for page in result)
                    changed_operands.update(page["digest"] for page in result if page["digest"] != root["digest"])
                return result

            def observed_rebalance(scope, pages):
                frame = {"scope": scope, "operands": []}
                frames.append(frame)
                try:
                    result = original_rebalance(scope, pages)
                    self.assertEqual(frame["operands"], [])
                    return result
                finally:
                    self.assertIs(frames.pop(), frame)

            def observed_node(root, scope, *, children=True):
                nonlocal node_depth
                # Only the two direct sibling reads in _rebalance are pair
                # operands; recursive child/overflow authentication is not.
                if frames and not node_depth and not pack_depth:
                    self.assertEqual(scope, frames[-1]["scope"])
                    frames[-1]["operands"].append(root)
                node_depth += 1
                try:
                    return original_node(root, scope, children=children)
                finally:
                    node_depth -= 1

            def observed_pack(scope, kind, items):
                nonlocal pack_depth
                operands = None
                if frames and not pack_depth:
                    frame = frames[-1]
                    self.assertEqual(scope, frame["scope"])
                    self.assertEqual(len(frame["operands"]), 2)
                    operands, frame["operands"] = frame["operands"], []
                pack_depth += 1
                try:
                    result = original_pack(scope, kind, items)
                finally:
                    pack_depth -= 1
                if operands is not None:
                    digests = {page["digest"] for page in operands}
                    requested = bool(digests & touched)
                    already_changed = bool(digests & changed_operands)
                    pairs["repacked_pairs"] += 1
                    pairs["touched_pairs" if requested else "untouched_pairs"] += 1
                    pairs["changed_operand_pairs" if already_changed else "unchanged_operand_pairs"] += 1
                    for page in result:
                        digest = page["digest"]
                        pair_outputs[digest] = pair_outputs.get(digest, 0) | (1 if requested else 2)
                        if requested:
                            touched.add(digest)
                        if digest not in digests:
                            changed_operands.add(digest)
                return result

            def action():
                with growth._operation():
                    if replacement is None:
                        value = growth._factor(posting.to_mapping())
                        delta = {posting.key: (value, value)}
                    else:
                        delta = {replacement.key: (None, growth._factor(replacement.to_mapping()))}
                    with (mock.patch.object(growth, "_update", new=observed_update),
                          mock.patch.object(growth, "_rebalance", new=observed_rebalance),
                          mock.patch.object(growth, "_node", new=observed_node),
                          mock.patch.object(growth, "_pack", new=observed_pack)):
                        return growth._commit(growth._finish(growth_scope, growth._update(expanded, growth_scope, delta)))

            boundary = self.connection.execute("SELECT COALESCE(MAX(rowid),0) FROM packed_posting_experiment").fetchone()[0]
            root, costs = measure(action, classify=True, selected=growth)
            self.assertEqual(pairs["touched_pairs"] + pairs["untouched_pairs"], pairs["repacked_pairs"])
            self.assertEqual(pairs["changed_operand_pairs"] + pairs["unchanged_operand_pairs"], pairs["repacked_pairs"])
            self.assertEqual((frames, node_depth, pack_depth), ([], 0, 0))
            # Intersect pair outputs with genuinely inserted reachable objects.
            # Hash attempts/staged intermediates are not charged as disk writes.
            attribution = {name: {"objects": 0, "encoded_bytes": 0}
                           for name in ("touched_pair_only", "untouched_pair_only", "both_pair_kinds", "other")}
            for digest, raw in self.connection.execute(
                    "SELECT digest,body FROM packed_posting_experiment WHERE rowid>?", (boundary,)):
                category = {1: "touched_pair_only", 2: "untouched_pair_only", 3: "both_pair_kinds"}.get(
                    pair_outputs.get(digest), "other")
                attribution[category]["objects"] += 1
                attribution[category]["encoded_bytes"] += len(raw.encode("utf-8"))
            self.assertEqual(sum(item["objects"] for item in attribution.values()), costs["new_objects"])
            self.assertEqual(sum(item["encoded_bytes"] for item in attribution.values()), costs["new_encoded_bytes"])
            growth_closed()
            return root, costs, pairs, attribution

        rebalance_cases = []
        initial_rebalance_totals = totals()
        initial_growth_relation = [(key, posting._canonical_bytes()) for key, posting in sorted(expected_growth.items())]
        for location, owner_ordinal in enumerate((0, 16, 31)):
            owner_id = f"evidence.growth.{owner_ordinal:03}"
            old = max((posting for key, posting in expected_growth.items() if key[1] == owner_id), key=lambda item: item.key[2])
            revised = next(replace(posting, metadata=old.metadata)
                           for scope, posting in self._entries(owner_id, "a" * (old.field_length + 1),
                               revision=old.key[2] + 1, scope="retained_history") if scope == growth_scope)
            self.assertNotIn(revised.key, expected_growth)
            self.assertEqual(revised.metadata, old.metadata)
            self.assertEqual(revised.positions, old.positions + (old.field_length,))
            for delta_kind, replacement in enumerate((None, revised)):
                self.connection.execute("SAVEPOINT isolated_rebalance_case")
                try:
                    changed_root, costs, pairs, attribution = rebalance_case(old, replacement)
                    expected = dict(expected_growth)
                    if replacement is not None:
                        expected[replacement.key] = replacement
                    self.assertEqual(growth_relation(changed_root),
                                     [(key, posting._canonical_bytes()) for key, posting in sorted(expected.items())])
                    self.assertEqual(growth_relation(expanded), initial_growth_relation)
                    # No-op logical identity is required; physical identity and
                    # writes are observations, not an assumed normalization bug.
                    rebalance_cases.append({"location": location, "delta_kind": delta_kind,
                        "initial_height": expanded["height"], "result_height": changed_root["height"],
                        "initial_memberships": len(expected_growth), "result_memberships": len(expected),
                        "physical_root_changed": int(changed_root["digest"] != expanded["digest"]),
                        "independent_relation_equal": 1, "old_root_equal": 1,
                        "measurement": costs, "pairs": pairs, "new_object_attribution": attribution})
                finally:
                    self.connection.execute("ROLLBACK TO isolated_rebalance_case")
                    self.connection.execute("RELEASE isolated_rebalance_case")
                self.assertEqual(totals(), initial_rebalance_totals)
                growth_closed()

        kept = {key: posting for ordinal, (key, posting) in enumerate(sorted(expected_growth.items())) if ordinal % 3 == 0}
        kept[first_posting.key] = first_posting
        with growth._operation():
            delta = {key: (growth._factor(posting.to_mapping()), None) for key, posting in expected_growth.items() if key not in kept}
            sparse = growth._commit(growth._finish(growth_scope, growth._update(expanded, growth_scope, delta)))
        self.assertLess(leaf_count(sparse), leaf_count(expanded))
        self.assertEqual(growth_relation(sparse), [(key, posting._canonical_bytes()) for key, posting in sorted(kept.items())])
        with growth._operation():
            delta = {key: (growth._factor(posting.to_mapping()), None) for key, posting in kept.items() if key != first_posting.key}
            collapsed = growth._commit(growth._finish(growth_scope, growth._update(sparse, growth_scope, delta)))
        self.assertEqual((collapsed["height"], collapsed["count"]), (0, 1))
        with growth._operation():
            empty = growth._commit(growth._finish(growth_scope, growth._update(
                collapsed, growth_scope, {first_posting.key: (growth._factor(first_posting.to_mapping()), None)},
            )))
        self.assertEqual((empty["height"], empty["count"], growth_relation(empty)), (0, 0, []))
        self.assertEqual(growth_relation(collapsed), [(first_posting.key, first_posting._canonical_bytes())])
        self.assertEqual(growth_relation(expanded), [(key, posting._canonical_bytes()) for key, posting in sorted(expected_growth.items())])

        large_posting = growth_entries[31][1]
        large_value = growth._get(expanded, growth_scope, large_posting.key)
        self.assertIn("overflow", growth._load(large_value["source"], "range-source")["value"])
        page = expanded
        while page["kind"] != "range-cell":
            children = growth._node(page, growth_scope)["children"]
            page = children[growth._route(children, large_posting.key)]
        encoded = next(item["value"] for item in growth._node(page, growth_scope)["entries"]
                       if tuple(item["key"]) == large_posting.key)
        self.assertIn("overflow", encoded)
        overflow_page = encoded["overflow"]
        while overflow_page["kind"] != "range-cell":
            overflow_page = growth._node(overflow_page, growth._OVERFLOW)["children"][0]
        for defect in ("missing", "corrupt"):
            self.connection.execute("SAVEPOINT overflow_fault")
            try:
                if defect == "missing":
                    self.connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (overflow_page["digest"],))
                else:
                    self.connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (overflow_page["digest"],))
                with self.assertRaises(IndexIntegrityError), growth._operation():
                    growth._get(expanded, growth_scope, large_posting.key)
            finally:
                self.connection.execute("ROLLBACK TO overflow_fault")
                self.connection.execute("RELEASE overflow_fault")
        self.assertEqual(growth_relation(expanded), [(key, posting._canonical_bytes()) for key, posting in sorted(expected_growth.items())])

        # The same existing oversized Posting also tests vector/chunk closure;
        # no larger synthetic corpus or alternative overflow implementation.
        vector_overflow = _MultiwayRangeDiscriminator(packed, page_bytes=1024, position_mode="shared")
        inventory_scope, inventory_posting = next(index_module.entries_for_inventory(
            project_id=PROJECT, mission_id=MISSION, revision_scope="retained_history", variant="root",
            kind="evidence", owner_id=large_posting.key[1], revision=large_posting.key[2],
            reference=large_posting.reference, payload_digest=large_posting.payload_digest,
            origin_commit=large_posting.origin_commit, metadata=large_posting.metadata))
        vector_large_entries = [(growth_scope, large_posting), (inventory_scope, inventory_posting)]
        with index_module._SortedEntries(vector_large_entries, integrity_error=IndexIntegrityError) as ordered:
            vector_large_root = vector_overflow.build(ordered)
        large_expected = {(scope, posting.key): posting for scope, posting in vector_large_entries}
        assert_relation(vector_overflow.iter_entries(vector_large_root), large_expected)
        with vector_overflow._operation():
            vector_large_value = vector_overflow._get(vector_overflow._get(vector_large_root, (), growth_scope),
                                                      growth_scope, large_posting.key)
            vector_body = vector_overflow._load(vector_large_value["position_vector"], "range-position-vector")
            self.assertIn("overflow", vector_body["value"])
            vector_chunk = vector_body["value"]["overflow"]
            while vector_chunk["kind"] != "range-cell":
                vector_chunk = vector_overflow._node(vector_chunk, vector_overflow._OVERFLOW)["children"][0]
        for defect in ("missing", "corrupt"):
            self.connection.execute("SAVEPOINT vector_chunk_fault")
            try:
                if defect == "missing":
                    self.connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (vector_chunk["digest"],))
                else:
                    self.connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (vector_chunk["digest"],))
                with self.assertRaises(IndexIntegrityError):
                    vector_overflow.posting(vector_large_root, growth_scope, large_posting.key)
                self.assertEqual((vector_overflow._cache, vector_overflow._pending, vector_overflow._depth,
                                  vector_overflow._cache_bytes), ({}, {}, 0, 0))
            finally:
                self.connection.execute("ROLLBACK TO vector_chunk_fault")
                self.connection.execute("RELEASE vector_chunk_fault")
        assert_relation(vector_overflow.iter_entries(vector_large_root), large_expected)
        rows[2]["position_sharing"].update(
            overflow_positions=len(large_posting.positions), overflow_vector_chunk_faults_rejected=1,
            empty_inventory_vector_verified=1, cache_peak_items=shared_positions.peak_cache_items,
            cache_peak_encoded_bytes=shared_positions.peak_cache_bytes,
            cache_items_limit=shared_positions.cache_items_limit,
            cache_encoded_bytes_limit=shared_positions.cache_bytes_limit,
        )
        # Reuse the existing 2048-position/qualified Posting, adding only one
        # alternating-gap vector to falsify an always-compact policy. Fresh
        # object tables avoid the already-built shared control subsidizing an
        # exact arm. These are physical Posting fixtures, not issued sources.
        oversized_modes = []
        sparse_positions = tuple(ordinal + ordinal // 2 for ordinal in range(len(large_posting.positions)))
        sparse_posting = replace(large_posting, key=("evidence", "evidence.position.sparse", 1),
                                 positions=sparse_positions, field_length=sparse_positions[-1] + 1)
        current_scope = (*growth_scope[:3], "current_at_cut", *growth_scope[4:])
        mode_entries = [*vector_large_entries, (current_scope, large_posting),
                        (growth_scope, sparse_posting), (growth_scope, first_posting)]
        for mode_id, mode in ((3, "oversized_exact"), (4, "oversized_compact"), (5, "oversized_compact")):
            with closing(sqlite3.connect(":memory:")) as mode_connection:
                mode_packed = _PackedPostingDiscriminator(mode_connection, leaf_bytes=2048)
                experiment = _MultiwayRangeDiscriminator(mode_packed, page_bytes=4096, position_mode=mode,
                                                        inline_posting_leaves=mode_id == 5)
                inline_oracle = _MultiwayRangeDiscriminator(mode_packed, page_bytes=4096)

                def mode_measure(action, *, classify=False):
                    return _measure_layout(self, mode_packed, experiment, action, classify=classify)

                def mode_closed():
                    self.assertEqual((experiment._depth, experiment._cache, experiment._pending,
                                      experiment._cache_bytes), (0, {}, {}, 0))

                with index_module._SortedEntries(mode_entries, integrity_error=IndexIntegrityError) as ordered:
                    mode_root, build_cost = mode_measure(lambda: experiment.build(ordered), classify=True)
                expected_mode = {(scope, posting.key): posting for scope, posting in mode_entries}
                saved_modes = [(mode_root, dict(expected_mode))]
                with experiment._operation():
                    mode_tree = experiment._get(mode_root, (), growth_scope)
                    dense_value = experiment._posting_get(mode_tree, growth_scope, large_posting.key)
                    sparse_value = experiment._posting_get(mode_tree, growth_scope, sparse_posting.key)
                    tiny_value = experiment._posting_get(mode_tree, growth_scope, first_posting.key)
                    dense_vector = experiment._load(dense_value["position_vector"], "range-position-vector")
                    dense_payload = experiment._decode(dense_vector["value"])
                    sparse_vector = experiment._load(sparse_value["position_vector"], "range-position-vector")
                    sparse_payload = experiment._decode(sparse_vector["value"])
                    inventory_value = experiment._posting_get(experiment._get(mode_root, (), inventory_scope),
                                                             inventory_scope, inventory_posting.key)
                    with inline_oracle._operation():
                        default_factor = inline_oracle._factor(first_posting.to_mapping())
                    self.assertEqual(canonical_json_bytes(tiny_value), canonical_json_bytes(default_factor))
                self.assertEqual(set(tiny_value), {"source", "positions", "field_length"})
                self.assertEqual(inventory_value["positions"], [])
                self.assertEqual(sparse_payload, {"positions": list(sparse_positions)})
                self.assertIn("overflow", sparse_vector["value"])
                if mode_id >= 4:
                    self.assertEqual(dense_payload, {"first": 0, "count": 2048, "gaps": [[1, 2047]]})
                    self.assertLess(len(canonical_json_bytes(dense_payload)),
                                    len(canonical_json_bytes({"positions": list(large_posting.positions)})))
                else:
                    self.assertEqual(dense_payload, {"positions": list(large_posting.positions)})
                _, point_cost = mode_measure(lambda: self.assertEqual(
                    experiment.posting(mode_root, growth_scope, large_posting.key)._canonical_bytes(),
                    large_posting._canonical_bytes()))
                mode_view = _LayoutSearchDiscriminator(experiment, mode_root)
                (mode_page, mode_more), page_cost = mode_measure(
                    lambda: mode_view.page(growth_scope[:-1], "a", 2))
                self.assertEqual([posting.key for posting in mode_page],
                                 sorted(posting.key for scope, posting in mode_entries if scope == growth_scope)[:2])
                self.assertTrue(mode_more)
                self.assertEqual(mode_view.page(growth_scope[:-1], "q", 2), ((), False))
                iterator = mode_view.search_field(growth_scope[:-1], "a")
                next(iterator)
                iterator.close()
                mode_closed()
                updates, previous, evolving = [], large_posting, mode_root
                for ordinal, (positions, length) in enumerate((
                    (large_posting.positions, large_posting.field_length),
                    (large_posting.positions, large_posting.field_length + 20),
                    (tuple(position + 1 for position in large_posting.positions), large_posting.field_length + 21),
                ), 1):
                    revision = large_posting.key[2] + ordinal
                    corrected = replace(large_posting, key=(*large_posting.key[:2], revision),
                                        reference=f"evidence:{large_posting.key[1]}@{revision}",
                                        payload_digest=hashlib.sha256(f"mode-correction-{ordinal}".encode()).hexdigest(),
                                        positions=positions, field_length=length)
                    remove, add = [(current_scope, previous)], [(growth_scope, corrected), (current_scope, corrected)]
                    evolving, cost = mode_measure(
                        lambda: experiment.replace_source(evolving, remove, add), classify=True)
                    del expected_mode[(current_scope, previous.key)]
                    expected_mode.update({(scope, posting.key): posting for scope, posting in add})
                    saved_modes.append((evolving, dict(expected_mode)))
                    with experiment._operation():
                        corrected_value = experiment._posting_get(experiment._get(evolving, (), growth_scope),
                                                                  growth_scope, corrected.key)
                    reused = corrected_value["position_vector"] == dense_value["position_vector"]
                    self.assertEqual(reused, ordinal < 3)
                    updates.append({"correction": ordinal, "same_owner_vector_reused": int(reused), **cost})
                    previous = corrected
                _, audit_cost = mode_measure(lambda: [
                    assert_relation(experiment.iter_entries(saved), wanted) for saved, wanted in saved_modes])
                retained_objects, retained_bytes = _layout_totals(mode_connection)
                with experiment._operation():
                    directory_values = list(experiment._items(evolving, ()))
                inline_directories = sum("inline_postings" in value for _scope, value in directory_values)
                self.assertEqual(inline_directories > 0, mode_id == 5)
                # Both vector envelopes and overflow pages reauthenticate in a
                # fresh request; no borrowed validation state survives errors.
                with experiment._operation():
                    chunk = sparse_vector["value"]["overflow"]
                    while chunk["kind"] != "range-cell":
                        chunk = experiment._node(chunk, experiment._OVERFLOW)["children"][0]
                for target, scope, posting in ((dense_value["source"], growth_scope, large_posting),
                                               (dense_value["position_vector"], growth_scope, large_posting),
                                               (chunk["digest"], growth_scope, sparse_posting)):
                    for fault in ("missing", "tamper"):
                        experiment.posting(mode_root, scope, posting.key)
                        mode_connection.execute("SAVEPOINT mode_fault")
                        try:
                            if fault == "missing":
                                mode_connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (target,))
                            else:
                                mode_connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (target,))
                            with self.assertRaises(IndexIntegrityError):
                                experiment.posting(mode_root, scope, posting.key)
                            mode_closed()
                        finally:
                            mode_connection.execute("ROLLBACK TO mode_fault")
                            mode_connection.execute("RELEASE mode_fault")
                with self.assertRaises(ValueError), experiment._operation():
                    experiment._posting(growth_scope, large_posting.key, {**dense_value, "field_length": 1})
                mode_closed()
                if mode_id >= 4:
                    malformed = [
                        {"first": True, "count": 2, "gaps": [[1, 1]]},
                        {"first": -1, "count": 2, "gaps": [[1, 1]]},
                        {"first": 0, "count": True, "gaps": []},
                        {"first": 0, "count": 0, "gaps": []},
                        {"first": 0, "count": 10**30, "gaps": [[1, 10**30 - 1]]},
                        {"first": 0, "count": 2, "gaps": [[1, 10**30]]},
                        {"first": 0, "count": 2, "gaps": [[10**30, 1]]},
                        {"first": 0, "count": 2, "gaps": [[0, 1]]},
                        {"first": 0, "count": 2, "gaps": [[-1, 1]]},
                        {"first": 0, "count": 2, "gaps": [[True, 1]]},
                        {"first": 0, "count": 2, "gaps": [[1, True]]},
                        {"first": 0, "count": 2, "gaps": [[1, 0]]},
                        {"first": 0, "count": 2, "gaps": [[1]]},
                        {"first": 0, "count": 2, "gaps": "invalid"},
                        {"first": 0, "count": 3, "gaps": [[1, 1], [1, 1]]},
                        {"first": 0, "count": 3, "gaps": [[1, 1]]},
                        {"first": 2, "count": 1, "gaps": []},
                        {"first": 0, "count": 1, "gaps": [], "unexpected": 1},
                    ]
                    for ordinal, payload in enumerate(malformed):
                        with (mock.patch.object(experiment, "_expand_position_runs") as expand,
                              self.assertRaises(IndexIntegrityError)):
                            experiment._vector_positions(payload, (*growth_scope[:-1], "aaa"),
                                                         4 if ordinal == 16 else 16)
                        expand.assert_not_called()
                    mixed = list(range(256)) + list(range(512, 768))
                    mixed_payload, _raw = experiment._position_payload(mixed)
                    self.assertEqual(mixed_payload, {"first": 0, "count": 512,
                                                    "gaps": [[1, 255], [257, 1], [1, 255]]})
                    self.assertEqual(experiment._vector_positions(mixed_payload, growth_scope, 768), mixed)
                    for bad_scope, bad_length in ((inventory_scope, None), (growth_scope, True),
                                                   (growth_scope, None), (growth_scope, 767)):
                        with (mock.patch.object(experiment, "_expand_position_runs") as expand,
                              self.assertRaises(IndexIntegrityError)):
                            experiment._vector_positions(mixed_payload, bad_scope, bad_length)
                        expand.assert_not_called()
                    # Rehashed, closed outer envelope does not make malformed
                    # run syntax valid; this traverses the ordinary read owner.
                    bad_digest = mode_packed._store("range-position-vector", value={"inline": malformed[14]})
                    with self.assertRaises(IndexIntegrityError), experiment._operation():
                        experiment._posting(growth_scope, large_posting.key,
                                            {**dense_value, "position_vector": bad_digest})
                    # Equivalent absolute encoding remains scientifically valid;
                    # readers do not rerun the writer's compression cost choice.
                    with experiment._operation():
                        exact = experiment._encode({"positions": list(large_posting.positions)})
                        references = (exact["overflow"]["digest"],) if "overflow" in exact else ()
                        absolute = experiment._write("range-position-vector", references, value=exact)
                        self.assertEqual(experiment._posting(growth_scope, large_posting.key,
                            {**dense_value, "position_vector": absolute})._canonical_bytes(), large_posting._canonical_bytes())
                transition_costs, direct_inline_costs = [], []
                if mode_id == 5:
                    def direct_inline_measure(action):
                        posting_pages = []
                        original_write = experiment._write

                        def observed_write(kind, references=(), **payload):
                            if kind in {"range-cell", "range-branch"} and payload["scope"] == list(growth_scope):
                                posting_pages.append(kind)
                            return original_write(kind, references, **payload)

                        with mock.patch.object(experiment, "_write", new=observed_write):
                            result, costs = mode_measure(action, classify=True)
                        # Persisted-row zero alone misses discarded staging.
                        self.assertEqual(posting_pages, [])
                        return result, {**costs, "posting_pages_staged": len(posting_pages)}

                    # Exercise representation transitions on the existing
                    # 96-posting fixture, not another corpus or tree engine.
                    initial_entries = growth_entries[:2]
                    with index_module._SortedEntries(initial_entries, integrity_error=IndexIntegrityError) as ordered:
                        small_root, costs = direct_inline_measure(lambda: experiment.build(ordered))
                    transition_costs.append({"transition": 0, **costs})
                    with experiment._operation():
                        small_tree = experiment._get(small_root, (), growth_scope)
                        self.assertIn("inline_postings", small_tree)
                        self.assertEqual(set(experiment._encode(small_tree)), {"inline"})
                    stored_before = mode_connection.execute(
                        "SELECT digest,kind,body FROM packed_posting_experiment ORDER BY digest").fetchall()
                    # Existing primitives reproduce the former tree-then-inline
                    # path on two entries; no second mutation engine/oracle.
                    with experiment._operation():
                        prior_tree = experiment._finalize_posting_tree(growth_scope, experiment._tree(growth_scope, [
                            (posting.key, experiment._factor(posting.to_mapping())) for _scope, posting in initial_entries]))
                        prior_root = experiment._commit(experiment._tree((), [(growth_scope, prior_tree)]))
                    self.assertEqual(prior_root, small_root)
                    self.assertEqual(stored_before, mode_connection.execute(
                        "SELECT digest,kind,body FROM packed_posting_experiment ORDER BY digest").fetchall())
                    complete_size = len(canonical_json_bytes(small_tree))
                    with mock.patch.object(experiment, "page_bytes", 3 * complete_size):
                        self.assertEqual(experiment._inline_posting_value(growth_scope, small_tree["inline_postings"]), small_tree)
                    with mock.patch.object(experiment, "page_bytes", 3 * complete_size - 1):
                        self.assertIsNone(experiment._inline_posting_value(growth_scope, small_tree["inline_postings"]))
                    # The bound fails before encoding a later invalid tail;
                    # this is a chooser test, not permission to read bad data.
                    self.assertIsNone(experiment._inline_posting_value(growth_scope, [
                        {"key": ["evidence", "too-large", 1], "value": {"padding": "x" * experiment.page_bytes}},
                        {"not_encoded": object()},
                    ]))
                    unchanged, costs = direct_inline_measure(
                        lambda: experiment.replace_source(small_root, initial_entries, initial_entries))
                    self.assertEqual(unchanged, small_root)
                    self.assertEqual((costs["new_objects"], costs["new_encoded_bytes"]), (0, 0))
                    direct_inline_costs.append({"case": 0, **costs})
                    original_posting = initial_entries[0][1]
                    corrected_posting = replace(original_posting,
                        key=(*original_posting.key[:2], original_posting.key[2] + 1),
                        reference=f"evidence:{original_posting.key[1]}@{original_posting.key[2] + 1}",
                        payload_digest=hashlib.sha256(b"direct-inline-correction").hexdigest())
                    mode_connection.execute("SAVEPOINT direct_inline_correction")
                    try:
                        corrected_root, costs = direct_inline_measure(lambda: experiment.replace_source(
                            small_root, [initial_entries[0]], [(growth_scope, corrected_posting)]))
                        direct_inline_costs.append({"case": 1, **costs})
                        corrected_entries = [(growth_scope, corrected_posting), initial_entries[1]]
                        assert_relation(experiment.iter_entries(corrected_root),
                                        {(scope, posting.key): posting for scope, posting in corrected_entries})
                        assert_relation(experiment.iter_entries(small_root),
                                        {(scope, posting.key): posting for scope, posting in initial_entries})
                        stored_after = mode_connection.execute(
                            "SELECT digest,kind,body FROM packed_posting_experiment ORDER BY digest").fetchall()
                        with experiment._operation():
                            self.assertIn("inline_postings", experiment._get(corrected_root, (), growth_scope))
                            old_cell = experiment._seal(growth_scope, "range-cell", small_tree["inline_postings"])
                            old_delta = {
                                original_posting.key: (experiment._factor(original_posting.to_mapping()), None),
                                corrected_posting.key: (None, experiment._factor(corrected_posting.to_mapping())),
                            }
                            old_result = experiment._finalize_posting_tree(growth_scope,
                                experiment._finish(growth_scope, experiment._update(old_cell, growth_scope, old_delta)))
                            old_result_root = experiment._commit(experiment._finish((), experiment._update(
                                small_root, (), {growth_scope: (small_tree, old_result)})))
                        self.assertEqual(old_result_root, corrected_root)
                        self.assertEqual(stored_after, mode_connection.execute(
                            "SELECT digest,kind,body FROM packed_posting_experiment ORDER BY digest").fetchall())
                        before_faults = _layout_totals(mode_connection)
                        for bad_removals, bad_additions in (
                            ([(growth_scope, replace(original_posting, field_length=original_posting.field_length + 1))], ()),
                            ((), [initial_entries[0]]),
                        ):
                            with self.assertRaisesRegex(IndexIntegrityError, "preimage differs"):
                                experiment.replace_source(small_root, bad_removals, bad_additions)
                            mode_closed()
                            self.assertEqual(_layout_totals(mode_connection), before_faults)
                    finally:
                        mode_connection.execute("ROLLBACK TO direct_inline_correction")
                        mode_connection.execute("RELEASE direct_inline_correction")
                    full_root, costs = mode_measure(
                        lambda: experiment.replace_source(small_root, (), growth_entries[2:]), classify=True)
                    transition_costs.append({"transition": 1, **costs})
                    with experiment._operation():
                        full_tree = experiment._get(full_root, (), growth_scope)
                        self.assertNotIn("inline_postings", full_tree)
                        self.assertGreater(full_tree["height"], 0)
                    small_again, costs = mode_measure(
                        lambda: experiment.replace_source(full_root, growth_entries[2:], ()), classify=True)
                    transition_costs.append({"transition": 2, **costs})
                    with experiment._operation():
                        self.assertIn("inline_postings", experiment._get(small_again, (), growth_scope))
                    empty_again, costs = direct_inline_measure(
                        lambda: experiment.replace_source(small_again, initial_entries, ()))
                    transition_costs.append({"transition": 3, **costs})
                    self.assertEqual(empty_again["count"], 0)
                    restored, costs = direct_inline_measure(
                        lambda: experiment.replace_source(empty_again, (), initial_entries))
                    self.assertEqual(restored, small_root)
                    direct_inline_costs.append({"case": 2, **costs})
                    for retained_root, retained_entries in ((small_root, initial_entries), (full_root, growth_entries),
                                                           (small_again, initial_entries), (empty_again, ())):
                        assert_relation(experiment.iter_entries(retained_root),
                                        {(scope, posting.key): posting for scope, posting in retained_entries})
                    ordered_small = sorted(posting.key for _scope, posting in initial_entries)
                    view = _LayoutSearchDiscriminator(experiment, small_root)
                    page, more = view.page(growth_scope[:-1], "a", 1)
                    self.assertEqual(([posting.key for posting in page], more), (ordered_small[:1], True))
                    page, more = view.page(growth_scope[:-1], "a", 1, after=page[-1].key)
                    self.assertEqual(([posting.key for posting in page], more), (ordered_small[1:], False))
                    self.assertIsNone(experiment.posting(small_root, growth_scope, ("evidence", "absent-inline", 1)))
                    self.assertEqual(list(experiment.postings(small_root, growth_scope, after=ordered_small[-1])), [])

                    def equivalent_overflow(value):
                        raw = canonical_json_bytes(value)
                        # Force an authenticated alternative wrapper that the
                        # normal writer's physical selection never produces.
                        with experiment._operation():
                            overflow = experiment._commit(experiment._tree(experiment._OVERFLOW, [
                                ((ordinal,), {"chunk": base64.b64encode(raw[offset:offset + 512]).decode("ascii")})
                                for ordinal, offset in enumerate(range(0, len(raw), 512))]))
                        return {"overflow": overflow, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}

                    wrapped = equivalent_overflow(small_tree)
                    with experiment._operation():
                        wrapped_root = experiment._commit(experiment._seal((), "range-cell", [
                            {"key": list(growth_scope), "value": wrapped}]))
                    assert_relation(experiment.iter_entries(wrapped_root),
                                    {(scope, posting.key): posting for scope, posting in initial_entries})

                    # Rehash a malformed enclosing directory page directly,
                    # bypassing the writer's refusal so ordinary reads must
                    # independently reject the bad inline value.
                    small_body = mode_packed._load(small_root["digest"], small_root["kind"])
                    self.assertEqual(small_root["kind"], "range-cell")
                    for fault in ("scope", "count", "boolean_count", "order", "duplicate", "key_kind",
                                  "key_revision", "entry_shape", "positions", "oversize"):
                        bad_body = json.loads(canonical_json_bytes(small_body))
                        bad_inline = bad_body["entries"][0]["value"]["inline"]
                        inline_entries = bad_inline["inline_postings"]
                        if fault == "scope":
                            bad_inline["scope"][-1] = "b"
                        elif fault == "count":
                            bad_inline["count"] += 1
                        elif fault == "boolean_count":
                            bad_inline["count"] = True
                        elif fault == "order":
                            inline_entries.reverse()
                        elif fault == "duplicate":
                            inline_entries[1] = dict(inline_entries[0])
                        elif fault == "key_kind":
                            inline_entries[0]["key"][0] = "context"
                        elif fault == "key_revision":
                            inline_entries[0]["key"][2] = True
                        elif fault == "entry_shape":
                            inline_entries[0]["unexpected"] = True
                        elif fault == "positions":
                            inline_entries[0]["value"]["inline"]["positions"] = [2]
                        else:
                            while len(canonical_json_bytes(bad_inline)) <= experiment.page_bytes // 3:
                                member = json.loads(canonical_json_bytes(inline_entries[0]))
                                member["key"][1] = f"evidence.inline-limit.{len(inline_entries):03}"
                                inline_entries.append(member)
                                bad_inline["count"] = len(inline_entries)
                        bad_body["used_bytes"] = len(canonical_json_bytes(bad_body["entries"]))
                        bad_digest = mode_packed._store("range-cell", **{
                            name: value for name, value in bad_body.items() if name not in {"domain", "profile", "kind"}})
                        bad_root = {**small_root, "digest": bad_digest, "used_bytes": bad_body["used_bytes"]}
                        with self.assertRaises(ValueError):
                            _LayoutSearchDiscriminator(experiment, bad_root).page(growth_scope[:-1], "a", 1)
                        mode_closed()
                        if fault == "oversize":
                            bad_body["entries"][0]["value"] = equivalent_overflow(bad_inline)
                            bad_body["used_bytes"] = len(canonical_json_bytes(bad_body["entries"]))
                            bad_digest = mode_packed._store("range-cell", **{
                                name: value for name, value in bad_body.items() if name not in {"domain", "profile", "kind"}})
                            bad_root = {**small_root, "digest": bad_digest, "used_bytes": bad_body["used_bytes"]}
                            with self.assertRaises(IndexIntegrityError):
                                experiment.posting(bad_root, growth_scope, initial_entries[0][1].key)
                            mode_closed()

                    # The reader admits equivalent absolute memberships even
                    # when the writer would externalize their positions. Force
                    # that legitimate member-overflow form under an inline leaf
                    # to prove its descendant closure, not just vector closure.
                    with experiment._operation():
                        source_value = experiment._factor(large_posting.to_mapping())
                        member_value = {"source": source_value["source"], "positions": list(large_posting.positions),
                                        "field_length": large_posting.field_length}
                        member_tree = experiment._finalize_posting_tree(growth_scope,
                            experiment._tree(growth_scope, [(large_posting.key, member_value)]))
                        self.assertIn("inline_postings", member_tree)
                        member_encoded = member_tree["inline_postings"][0]["value"]
                        self.assertIn("overflow", member_encoded)
                        member_root = experiment._commit(experiment._tree((), [(growth_scope, member_tree)]))
                        member_chunk = member_encoded["overflow"]
                        while member_chunk["kind"] != "range-cell":
                            member_chunk = experiment._node(member_chunk, experiment._OVERFLOW)["children"][0]
                    assert_relation(experiment.iter_entries(member_root), {(growth_scope, large_posting.key): large_posting})
                    for fault in ("missing", "tamper"):
                        experiment.posting(member_root, growth_scope, large_posting.key)
                        mode_connection.execute("SAVEPOINT inline_member_fault")
                        try:
                            if fault == "missing":
                                mode_connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (member_chunk["digest"],))
                            else:
                                mode_connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (member_chunk["digest"],))
                            with self.assertRaises(IndexIntegrityError):
                                experiment.posting(member_root, growth_scope, large_posting.key)
                            mode_closed()
                        finally:
                            mode_connection.execute("ROLLBACK TO inline_member_fault")
                            mode_connection.execute("RELEASE inline_member_fault")
                    assert_relation(experiment.iter_entries(member_root), {(growth_scope, large_posting.key): large_posting})
                mode_closed()
                self.assertLessEqual(experiment.peak_cache_items, experiment.cache_items_limit)
                self.assertLessEqual(experiment.peak_cache_bytes, experiment.cache_bytes_limit)
                oversized_modes.append({"variant": mode_id, "build": build_cost, "point": point_cost,
                    "page": page_cost, "updates": updates, "all_roots_audit": audit_cost,
                    "positions": len(large_posting.positions),
                    "dense_payload_bytes": len(canonical_json_bytes(dense_payload)),
                    "sparse_payload_bytes": len(canonical_json_bytes(sparse_payload)),
                    "writer_threshold_bytes": experiment.page_bytes // 3,
                    "page_payload_bytes": experiment.page_bytes,
                    "inline_directory_values": inline_directories,
                    "external_directory_values": len(directory_values) - inline_directories,
                    "final_directory_height": evolving["height"],
                    "total_retained_objects": retained_objects, "total_retained_encoded_bytes": retained_bytes,
                    "tiny_inline_default_bytes_verified": 1, "sparse_exact_fallback_verified": 1,
                    "complete_old_roots_verified": 1, "missing_tamper_bounds_cleanup_verified": 1,
                    "compact_preexpansion_checks_verified": int(mode_id >= 4),
                    "inline_transitions_verified": int(mode_id == 5), "inline_transition_costs": transition_costs,
                    "direct_inline_costs": direct_inline_costs, "direct_inline_encoding_preserved": int(mode_id == 5),
                    "direct_inline_preimages_and_noop_verified": int(mode_id == 5),
                    "cache_peak_items": experiment.peak_cache_items,
                    "cache_peak_encoded_bytes": experiment.peak_cache_bytes})
        rows[2]["oversized_position_modes"] = oversized_modes
        rows[2]["occurrence_modes"] = self._occurrence_comparison()
        for experiment in (growth, ranges, page_ranges, shared_positions, vector_pages, vector_overflow):
            self.assertLessEqual(experiment.peak_cache_items, experiment.cache_items_limit)
            self.assertLessEqual(experiment.peak_cache_bytes, experiment.cache_bytes_limit)
            self.assertEqual((experiment._cache, experiment._pending), ({}, {}))
        rows[1].update(
            page_payload_bytes=ranges.page_bytes, cache_peak_items=ranges.peak_cache_items,
            cache_peak_encoded_bytes=ranges.peak_cache_bytes, cache_items_limit=ranges.cache_items_limit,
            cache_encoded_bytes_limit=ranges.cache_bytes_limit, growth_page_payload_bytes=growth.page_bytes,
            growth_initial_height=initial["height"], growth_expanded_height=expanded["height"],
            growth_collapsed_height=collapsed["height"], growth_empty_count=empty["count"],
            growth_expanded_leaf_pages=leaf_count(expanded), growth_sparse_leaf_pages=leaf_count(sparse),
            overflow_position_count=len(large_posting.positions),
            overflow_metadata_utf8_bytes=len(large_posting.metadata["qualification"].encode("utf-8")),
            query_page_scope_verified=1, query_close_failure_cleanup_verified=1,
            query_next_request_reauth_verified=1,
            query_page_costs=query_page_costs, growth_query_page_costs=growth_query_page_costs,
            single_record_validation_verified=1, warm_scope_summary_checks_verified=1,
            false_to_true_unrouted_child_checks_verified=1, eviction_discards_validation_verified=1,
            cache_pressure_loads=pressure_loads, cache_pressure_unique_objects=pressure_unique,
            default_encoding_fixture_unchanged=1, default_encoding_objects_checked=3,
            default_encoding_bytes_checked=sum(map(len, (legacy_source_raw, legacy_cell_raw, legacy_root_raw))),
            rebalance_cases=rebalance_cases,
        )
        self.assertTrue(all(len(row) <= 128 for row in rows))

        print("CUMULATIVE_INDEX_RANGE_UPDATE_CONTROL=" + json.dumps({"measurements": rows, "limits": [
            "Variant 0 authenticates its old relation and rebuilds the whole-manifest control after exact delta validation. Variant 1 uses unchanged byte-packed multiway pages; variant 2 enables position-vector sharing in that same helper. Expected relations remain source-derived oracles.",
            "All three updates start from the same retained object union; savepoint rollback prevents one update subsidizing another. The added initial vector graph changes shared preparation/SQLite state, so old elapsed measurements are not a causal comparison.",
            "Nested variants 3/4/5 use fresh tables, matching4096-byte pages and the existing2048-position Posting plus alternating gaps;5 adds bounded inline posting leaves. Sorting is outside build. Earlier1024-byte measurements are not causal timing comparisons; old1024 growth/cache controls remain. These are not issued sources or Mission-scale qualification.",
            "Current production persist already writes only reachable final nodes; measurements do not attribute its node growth to writing intermediate ancestors.",
            "Selected-directory fixtures preserve growth/collapse/overflow and cleanup. One authenticated object record retains distinct basic/child proof states under the same limits. Per-page counters isolate within-page rereads; no cross-page cache or sibling-check relaxation.",
            "Occurrence modes4/6 use eight256-codepoint source fixtures, not Store custody.6 separately measures logical and source-shaped four-root audits. The latter spills source text/descriptors and inverse rows, retaining one actual map, one expected field gram map, source text and prior-owner presence plus the bounded LRU; no RSS claim. Both share structural verification. Source fixtures still materialize; physical counts are not logical counts. Rebalance cases are retained additions.",
            "Page bounds are payload JSON, not envelopes/RSS. Mode6 derived maps share the128-entry/2MiB LRU with summary/scope rechecks and over-budget refusal. Bootstrap spills rows/level frontiers and writes final pages transactionally; tail peaks are PER active frame, overflow can nest frames. One source group/largest value still materializes. Other builders/deltas remain materialized; audit disk sorting adds IO. Default envelopes are checked independently.",
            "Oversized values have authenticated chunk trees; arbitrary oversized routing keys, a streaming production builder and crash/restart behavior are not qualified.",
            "Mutations persist only reachable staged objects; occurrence bootstrap writes final pages under caller rollback, with no full pending graph. Its packed bulk shape may differ from prior incremental bootstrap. Direct-inline zero-staging and tree-path byte oracles remain; transient encodings are charged. Categories classify whole objects; compare totals. Vector chunks remain overflow. Transition costs use the existing object union.",
            "Modes0-5 retain Posting deltas;6 accepts OwnerContentDelta sources, checks old qualified fields against authenticated maps and shares no prepared oracle with audit. No expanded update fallback remains. Current/retained inventories and Capture descriptors stay exact; presence is once/source. Largest maps/vectors and explicit source deltas still materialize. Audit rejects ordinary lexical storage and checks inventories/inverses separately. Query seeks never walk from revision1.",
            "Length-only refers to the lexical positions/length payload; revision/source bindings may also change in those memberships. Census work is outside timed phases.",
            "Point, negative and successor reads authenticate routed cells and direct child summaries; complete source relation and old roots are separately compared.",
            "Outward Posting validation and source-qualified meaning remain exact. Compact bounds precede expansion. Writers keep small leaves inline; readers accept equivalent authenticated overflow within the same decoded scope/count/order/byte bound, and equivalent absolute vectors without optimality proof. Source preimages check typed offsets, not encoded equality. Positions still materialize. Custody, public queries, migration and production atomicity remain unqualified.",
            "New encoded bytes count retained object JSON, not SQLite pages/WAL, scratch, physical IO or RSS; single-run instrumentation affects elapsed time.",
            "Object loads count authenticated persisted decodes; SELECTs include collision probes, not scratch SQL. Page/source/vector authentication retains digest/hash counters. helper_canonical_json counts calls/UTF-8 bytes/time through both local encoders (domain-normalizing and proven-native JSON), excluding production Posting/source serializers. Cache hits still validate full memberships; vector overflow remains page loads.",
            "Object-encoding hashes include transient candidate pages and already-existing content, not just newly persisted objects. Other hashes include overflow payload digests. Attribution sets and canonical timer wrappers add instrumentation cost; compare within this run, not timing against earlier controls.",
        ]}, sort_keys=True), flush=True)

    def test_packed_factored_candidate_rejects_auth_range_count_and_order_corruption(self):
        entries = [entry for ordinal in range(6)
                   for entry in self._entries(f"evidence.packed.{ordinal}", "abcde Straße qualified")]
        packed = _PackedPostingDiscriminator(self.connection, leaf_bytes=16_384)
        with index_module._SortedEntries(entries, integrity_error=IndexIntegrityError) as ordered:
            root = packed.build(ordered)
        self.connection.commit()
        with index_module._SortedEntries(entries, integrity_error=IndexIntegrityError) as source:
            expected = [(scope, posting.key, posting.to_mapping())
                        for scope, posting in source.iter_entries()]
        self.assertEqual([(scope, posting.key, posting.to_mapping())
                          for scope, posting in packed.iter_entries(root)], expected)
        self.assertTrue(expected)
        for defect in ("missing", "hash", "canonical", "kind", "domain", "profile", "scope", "range", "count", "order", "positions", "source"):
            with self.subTest(defect=defect):
                self.connection.execute("SAVEPOINT corruption")
                try:
                    manifest = json.loads(self.connection.execute(
                        "SELECT body FROM packed_posting_experiment WHERE digest=?", (root,),
                    ).fetchone()[0])
                    directory = manifest["directories"][0]
                    summary = directory["leaves"][0]
                    leaf = json.loads(self.connection.execute(
                        "SELECT body FROM packed_posting_experiment WHERE digest=?", (summary["digest"],),
                    ).fetchone()[0])
                    self.assertGreaterEqual(len(leaf["entries"]), 3)
                    changed_root = root
                    if defect == "missing":
                        self.connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (summary["digest"],))
                    elif defect == "hash":
                        self.connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (summary["digest"],))
                    elif defect == "canonical":
                        # Same decoded body and digest, but different stored
                        # bytes: the shared primitive must reject that extent.
                        self.connection.execute("UPDATE packed_posting_experiment SET body=? WHERE digest=?",
                            (json.dumps(leaf, indent=2), summary["digest"]))
                    elif defect == "kind":
                        self.connection.execute("UPDATE packed_posting_experiment SET kind='source' WHERE digest=?",
                            (summary["digest"],))
                    elif defect in {"domain", "profile"}:
                        leaf[defect] = "wrong"
                        raw = canonical_json_bytes(leaf)
                        summary["digest"] = hashlib.sha256(raw).hexdigest()
                        self.connection.execute("INSERT INTO packed_posting_experiment VALUES (?,?,?)",
                            (summary["digest"], "leaf", raw.decode("utf-8")))
                        changed_root = packed._store("manifest", **{
                            key: value for key, value in manifest.items() if key not in {"domain", "profile", "kind"}
                        })
                    elif defect == "source":
                        self.connection.execute("UPDATE packed_posting_experiment SET body='{}' WHERE digest=?", (leaf["entries"][0]["source"],))
                    else:
                        if defect == "scope":
                            leaf["scope"][-1] = "other gram"
                        elif defect == "range":
                            leaf["first"] = leaf["last"]
                        elif defect == "count":
                            leaf["count"] += 1
                        elif defect == "order":
                            leaf["entries"][1], leaf["entries"][2] = leaf["entries"][2], leaf["entries"][1]
                        else:
                            leaf["entries"][0]["positions"] = [-1]
                        summary["digest"] = packed._store("leaf", **{
                            key: value for key, value in leaf.items() if key not in {"domain", "profile", "kind"}
                        })
                        changed_root = packed._store("manifest", **{
                            key: value for key, value in manifest.items() if key not in {"domain", "profile", "kind"}
                        })
                    with self.assertRaises((IndexIntegrityError, ValueError)):
                        list(packed.iter_entries(changed_root))
                finally:
                    self.connection.execute("ROLLBACK TO corruption")
                    self.connection.execute("RELEASE corruption")
                self.assertEqual([(scope, posting.key, posting.to_mapping())
                                  for scope, posting in packed.iter_entries(root)], expected)


if __name__ == "__main__":
    unittest.main()
