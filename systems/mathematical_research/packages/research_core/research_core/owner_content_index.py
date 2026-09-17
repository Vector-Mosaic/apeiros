"""Store-private, authenticated positional access to authorized owner projections.

The Store supplies the durable connection, schema, sealed descriptor and writer
transaction. This module owns no authorization or source projection. Explicit
bootstrap/audit may use a separately connected, auto-deleted sort scratch file;
that scratch never attaches to or changes the protected Store schema.
Reads follow authenticated AVL paths; SQL absence alone never proves a miss.
Keys use Python tuple order with numeric revision ordinals (not JSON text order).
The directory and each posting tree have distinct hash domains/scopes.  Complete
source-to-index rederivation remains the Store audit owner's responsibility.
"""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import tempfile
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from .json_support import canonical_json_bytes, loads_strict_json, loads_strict_json_object
from .owner_content_projection import (
    CHECKPOINT_PRESENCE_FIELDS,
    PROJECTION_FIELDS,
    SEARCH_FIELDS,
)


DirectoryKey = tuple[str, ...]
PostingKey = tuple[str, str, int] | tuple[str, str]
_VARIANT_KINDS = {
    variant: frozenset(kinds) for variant, kinds in PROJECTION_FIELDS.items()
}
_PRESENCE_FIELDS = CHECKPOINT_PRESENCE_FIELDS
_DOMAIN = "mathematical_research.owner_content_index.v1"
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _hash(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _digest(value: Any) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _integer(value: Any, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def _json_metadata(value: Any) -> bool:
    if isinstance(value, Mapping):
        return all(isinstance(key, str) and _json_metadata(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return all(_json_metadata(item) for item in value)
    return (value is None or type(value) in (str, int, bool)
            or (type(value) is float and math.isfinite(value)))


def lexical_directory_key(
    project_id: str, mission_id: str, revision_scope: str, variant: str,
    kind: str, field: str, gram: str,
) -> DirectoryKey:
    key = ("lexical", project_id, mission_id, revision_scope, variant, kind, field, gram)
    _validate_directory_key(key)
    return key


def presence_directory_key(
    project_id: str, mission_id: str, kind: str, field: str,
) -> DirectoryKey:
    key = ("current_field_presence", project_id, mission_id, kind, field)
    _validate_directory_key(key)
    return key


def inventory_directory_key(
    project_id: str, mission_id: str, revision_scope: str, variant: str, kind: str,
) -> DirectoryKey:
    key = ("owner_inventory", project_id, mission_id, revision_scope, variant, kind)
    _validate_directory_key(key)
    return key


def _validate_directory_key(key: DirectoryKey) -> None:
    if not isinstance(key, tuple) or any(not isinstance(x, str) for x in key):
        raise ValueError("owner content directory key must be a string tuple")
    if key and key[0] == "lexical":
        if (
            len(key) != 8 or not key[1] or not key[2]
            or key[3] not in ("retained_history", "current_at_cut")
            or key[5] not in _VARIANT_KINDS.get(key[4], ())
            or key[6] not in SEARCH_FIELDS
            or not 1 <= len(key[7]) <= 3 or key[7] != key[7].casefold()
        ):
            raise ValueError("owner content lexical key is outside its closed profile")
    elif key and key[0] == "owner_inventory":
        if (
            len(key) != 6 or not key[1] or not key[2]
            or key[3] not in ("retained_history", "current_at_cut")
            or key[5] not in _VARIANT_KINDS.get(key[4], ())
        ):
            raise ValueError("owner content inventory key is outside its closed profile")
    elif key and key[0] == "current_field_presence":
        if (len(key) != 5 or not key[1] or not key[2]
                or key[4] not in _PRESENCE_FIELDS.get(key[3], ())):
            raise ValueError("owner content presence key is outside its closed profile")
    else:
        raise ValueError("owner content directory namespace is unknown")


@dataclass(frozen=True)
class Posting:
    key: PostingKey
    reference: str
    payload_digest: str
    origin_commit: int
    positions: tuple[int, ...] = ()
    field_length: int | None = None
    source_origin_commit: int | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def _canonical_bytes(self) -> bytes:
        """Encode the exact posting value without retaining caller-owned data."""
        if not isinstance(self.metadata, Mapping) or not _json_metadata(self.metadata):
            raise ValueError("owner content posting metadata must be finite string-keyed JSON")
        value = {
            "reference": self.reference, "payload_digest": self.payload_digest,
            "origin_commit": self.origin_commit,
            "source_origin_commit": (
                self.origin_commit if self.source_origin_commit is None
                else self.source_origin_commit
            ),
            "positions": list(self.positions), "field_length": self.field_length,
            "metadata": dict(self.metadata),
        }
        return canonical_json_bytes(value)

    def to_mapping(self) -> dict[str, Any]:
        return dict(loads_strict_json_object(self._canonical_bytes()))


def _validate_posting_value(key: tuple[Any, ...], value: Mapping[str, Any], scope: DirectoryKey) -> None:
    """Validate a posting without allocating a discarded outward copy."""
    if set(value) != {
        "reference", "payload_digest", "origin_commit", "source_origin_commit",
        "positions", "field_length", "metadata",
    }:
        raise ValueError("owner content posting value has an unknown shape")
    lexical = scope[0] == "lexical"
    revisioned = scope[0] != "current_field_presence"
    kind = scope[5] if revisioned else scope[3]
    positions = value["positions"]
    if (
        len(key) != (3 if revisioned else 2) or key[0] != kind
        or not isinstance(key[1], str) or not key[1]
        or (revisioned and not _integer(key[2]))
        or not isinstance(value["reference"], str) or not value["reference"]
        or not _digest(value["payload_digest"])
        or not _integer(value["origin_commit"])
        or not _integer(value["source_origin_commit"])
        or value["source_origin_commit"] > value["origin_commit"]
        or not isinstance(value["metadata"], Mapping) or not _json_metadata(value["metadata"])
        or not isinstance(positions, list)
        or any(not _integer(position) for position in positions)
        or any(a >= b for a, b in zip(positions, positions[1:]))
    ):
        raise ValueError("owner content posting identity, origin or positions are invalid")
    if lexical:
        if (not positions or not _integer(value["field_length"], len(scope[7]))
                or positions[-1] + len(scope[7]) > value["field_length"]):
            raise ValueError("owner content positions exceed the casefolded field")
    elif positions or value["field_length"] is not None:
        raise ValueError("nonlexical postings cannot contain lexical positions")


def _posting_from_value(key: tuple[Any, ...], value: Mapping[str, Any], scope: DirectoryKey) -> Posting:
    _validate_posting_value(key, value, scope)
    return Posting(
        key=key, reference=value["reference"], payload_digest=value["payload_digest"],
        origin_commit=value["origin_commit"], positions=tuple(value["positions"]),
        field_length=value["field_length"], source_origin_commit=value["source_origin_commit"],
        metadata=loads_strict_json_object(canonical_json_bytes(value["metadata"])),
    )


def _tuple_sort_key(key: tuple[Any, ...]) -> bytes:
    """Injective byte order for the existing string/nonnegative-integer tuples."""
    components = []
    for part in key:
        if isinstance(part, str):
            # UTF-8 preserves scalar codepoint order. Escaped NUL and a smaller
            # terminator retain Python's string-prefix and tuple-prefix order.
            components.append(b"s" + part.encode("utf-8").replace(b"\0", b"\0\xff") + b"\0\0")
        elif _integer(part):
            digits = str(part).encode("ascii")
            # Do not narrow the posting codec's integers to SQLite int64.
            components.append(b"i" + b"\1" * len(digits) + b"\0" + digits)
        else:
            raise ValueError("owner content sort key has an unsupported component")
    return b"".join(components)


class _SortedEntries:
    """One explicit bootstrap/audit's private disk-backed, bounded-cache sort.

    Values are validated before insertion. Exact-key duplicates retain the
    first value under the existing mapping-equality rule; conflicting values
    fail. Directory and posting keys are distinct BLOB columns, never JSON
    textual ordering or a narrowed SQLite numeric ordinal. The context owns a
    private temporary directory and fixed ordinary disk database, closing the
    connection before removing the directory on success or failure.
    """

    def __init__(
        self, entries: Iterable[tuple[DirectoryKey, Posting]],
        *, integrity_error: Callable[[str], Exception] = ValueError,
    ) -> None:
        self._entries = entries
        self._integrity_error = integrity_error
        self._connection: sqlite3.Connection | None = None
        self._directory: tempfile.TemporaryDirectory | None = None

    def __enter__(self) -> _SortedEntries:
        if self._connection is not None or self._directory is not None:
            raise ValueError("owner content scratch is already open")
        self._directory = tempfile.TemporaryDirectory(prefix="rh-owner-content-")
        try:
            # An anonymous main DB can become memory-backed at open time under
            # SQLite compile defaults, before a later temp_store pragma applies.
            connection = sqlite3.connect(str(Path(self._directory.name) / "main.sqlite3"))
            self._connection = connection
            # Requested page-cache budget, not a whole-process memory ceiling.
            connection.execute("PRAGMA cache_size = -2048")
            connection.execute("PRAGMA temp_store = FILE")
            connection.execute("CREATE TABLE entries ("
                "directory_sort BLOB NOT NULL, posting_sort BLOB NOT NULL, "
                "directory_json TEXT NOT NULL, key_json TEXT NOT NULL, value_json TEXT NOT NULL, "
                "PRIMARY KEY (directory_sort, posting_sort)) WITHOUT ROWID")
            for directory, posting in self._entries:
                _validate_directory_key(directory)
                encoded_value = posting._canonical_bytes()
                value = loads_strict_json_object(encoded_value)
                _validate_posting_value(posting.key, value, directory)
                directory_sort, posting_sort = _tuple_sort_key(directory), _tuple_sort_key(posting.key)
                inserted = connection.execute(
                    "INSERT INTO entries VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
                    (directory_sort, posting_sort, canonical_json_bytes(directory).decode("utf-8"),
                     canonical_json_bytes(posting.key).decode("utf-8"), encoded_value.decode("utf-8")),
                ).rowcount
                if not inserted:
                    previous = connection.execute(
                        "SELECT value_json FROM entries WHERE directory_sort=? AND posting_sort=?",
                        (directory_sort, posting_sort),
                    ).fetchone()
                    if previous is None or loads_strict_json_object(previous[0]) != value:
                        raise self._integrity_error("owner content index: source rederivation has conflicting membership")
            connection.commit()
            self._entries = ()
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_exception: Any) -> None:
        try:
            if self._connection is not None:
                self._connection.close()
        finally:
            self._connection = None
            if self._directory is not None:
                self._directory.cleanup()
                self._directory = None

    def _database(self) -> sqlite3.Connection:
        if self._connection is None:
            raise ValueError("owner content scratch is not open")
        return self._connection

    @property
    def directory_count(self) -> int:
        return int(self._database().execute(
            "SELECT COUNT(*) FROM (SELECT directory_sort FROM entries GROUP BY directory_sort)"
        ).fetchone()[0])

    def groups(self) -> Iterator[tuple[DirectoryKey, int]]:
        for directory, count in self._database().execute(
            "SELECT directory_json, COUNT(*) FROM entries "
            "GROUP BY directory_sort ORDER BY directory_sort"
        ):
            yield tuple(loads_strict_json(directory)), int(count)

    def _values(self, directory: DirectoryKey) -> Iterator[tuple[PostingKey, Mapping[str, Any]]]:
        for key, value in self._database().execute(
            "SELECT key_json, value_json FROM entries WHERE directory_sort=? ORDER BY posting_sort",
            (_tuple_sort_key(directory),),
        ):
            yield tuple(loads_strict_json(key)), loads_strict_json_object(value)

    def iter_entries(self) -> Iterator[tuple[DirectoryKey, Posting]]:
        for directory, key, value in self._database().execute(
            "SELECT directory_json, key_json, value_json FROM entries ORDER BY directory_sort, posting_sort"
        ):
            scope = tuple(loads_strict_json(directory))
            yield scope, _posting_from_value(tuple(loads_strict_json(key)), loads_strict_json_object(value), scope)


def entries_for_inventory(
    *, project_id: str, mission_id: str, revision_scope: str, variant: str,
    kind: str, owner_id: str, revision: int, reference: str, payload_digest: str,
    origin_commit: int, source_origin_commit: int | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> Iterator[tuple[DirectoryKey, Posting]]:
    """Descriptor-only keyed inventory; no owner-text or capture-body scan."""
    directory = inventory_directory_key(project_id, mission_id, revision_scope, variant, kind)
    posting = Posting(
        (kind, owner_id, revision), reference, payload_digest, origin_commit,
        source_origin_commit=source_origin_commit, metadata=metadata or {},
    )
    _validate_posting_value(posting.key, posting.to_mapping(), directory)
    yield directory, posting


def _field_gram_positions(fields: Mapping[str, str]) -> Iterator[tuple[str, int, dict[str, list[int]]]]:
    """The single lexical derivation, before physical Posting/source factoring.

    One field's complete gram map is materialized, as in the Posting wrapper;
    this is not a constant-memory claim for arbitrarily large fields.
    """
    for name in sorted(fields):
        if not isinstance(fields[name], str):
            raise ValueError("owner search projections must supply strings")
        content = fields[name].casefold()
        grams: dict[str, list[int]] = {}
        for width in (1, 2, 3):
            for position in range(len(content) - width + 1):
                grams.setdefault(content[position:position + width], []).append(position)
        yield name, len(content), grams


def entries_for_fields(
    *, project_id: str, mission_id: str, revision_scope: str, variant: str,
    kind: str, owner_id: str, revision: int, reference: str, payload_digest: str,
    origin_commit: int, fields: Mapping[str, str], source_origin_commit: int | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> Iterator[tuple[DirectoryKey, Posting]]:
    """Derive only supplied authorized fields, with exact casefold substring rules."""
    for name, field_length, grams in _field_gram_positions(fields):
        for gram in sorted(grams):
            directory = lexical_directory_key(
                project_id, mission_id, revision_scope, variant, kind, name, gram,
            )
            posting = Posting(
                (kind, owner_id, revision), reference, payload_digest, origin_commit,
                tuple(grams[gram]), field_length, source_origin_commit, metadata or {},
            )
            _validate_posting_value(posting.key, posting.to_mapping(), directory)
            yield directory, posting
        # Release the preceding field before the derivation generator builds
        # the next map; extraction must not retain two full field maps here.
        del grams


def entries_for_presence(
    *, project_id: str, mission_id: str, kind: str, owner_id: str,
    reference: str, payload_digest: str, origin_commit: int,
    document: Mapping[str, Any], source_origin_commit: int | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> Iterator[tuple[DirectoryKey, Posting]]:
    """Preserve precisely the five existing bool(document.get(field, ())) predicates."""
    for name in _PRESENCE_FIELDS.get(kind, ()):
        if bool(document.get(name, ())):
            directory = presence_directory_key(project_id, mission_id, kind, name)
            posting = Posting(
                (kind, owner_id), reference, payload_digest, origin_commit,
                source_origin_commit=source_origin_commit, metadata=metadata or {},
            )
            _validate_posting_value(posting.key, posting.to_mapping(), directory)
            yield directory, posting


def empty_descriptor(profile_digest: str) -> dict[str, Any]:
    if not _digest(profile_digest):
        raise ValueError("owner content projection profile digest is invalid")
    return {
        "contract_version": 1, "projection_profile_digest": profile_digest,
        "root_digest": _hash({"domain": _DOMAIN, "profile": profile_digest, "empty": "directory"}),
        "entry_count": 0,
    }


@dataclass(frozen=True)
class _Node:
    digest: str
    kind: str
    scope: DirectoryKey
    key: tuple[Any, ...]
    value: Mapping[str, Any]
    left: Mapping[str, Any] | None
    right: Mapping[str, Any] | None
    height: int
    count: int

    def body(self, profile: str) -> dict[str, Any]:
        return {
            "domain": _DOMAIN, "profile": profile, "kind": self.kind,
            "scope": list(self.scope), "key": list(self.key), "value": dict(self.value),
            "left": self.left, "right": self.right, "height": self.height, "count": self.count,
        }


class OwnerContentIndex:
    """One request/mutation's bounded-path view of an existing Store descriptor.

    Call ``persist`` only inside the sole Store writer's transaction. It neither
    opens nor commits a transaction. Cached read nodes are bounded; mutations
    retain reachable new paths and the current entry's construction scratch,
    not superseded paths from earlier entries in the same transaction.
    ``node_reads`` and ``nodes_written`` count physical node access, not results.
    """

    def __init__(
        self, connection: sqlite3.Connection, profile_digest: str,
        descriptor: Mapping[str, Any] | None = None,
        *, integrity_error: Callable[[str], Exception] = ValueError,
    ) -> None:
        self.connection = connection
        self.profile_digest = profile_digest
        self.integrity_error = integrity_error
        empty = empty_descriptor(profile_digest)
        selected = empty if descriptor is None else descriptor
        if (not isinstance(selected, Mapping) or set(selected) != set(empty) or selected["contract_version"] != 1
                or type(selected["contract_version"]) is not int
                or selected["projection_profile_digest"] != profile_digest
                or not _digest(selected["root_digest"])
                or not _integer(selected["entry_count"])):
            self._fail("descriptor is not the registered closed contract")
        self._empty = empty["root_digest"]
        self.root_digest = None if selected["root_digest"] == self._empty else selected["root_digest"]
        self.entry_count = selected["entry_count"]
        self._cache: OrderedDict[str, _Node] = OrderedDict()
        self._new: dict[str, _Node] = {}
        # Incoming edges from staged nodes and the protected current root.
        # Persisted targets also participate: a later _make may recreate their
        # digest while an existing staged parent still points to it.
        self._new_references: dict[str, int] = {}
        self._unreferenced_new: set[str] = set()
        self._retain(self.root_digest)
        self.node_reads = 0
        self.nodes_written = 0
        if self.root_digest is None:
            if self.entry_count:
                self._fail("empty directory has nonzero cardinality")
        else:
            root = self._checked(self.root_digest, "directory", ())
            if root.count != self.entry_count:
                self._fail("directory root cardinality differs from descriptor")

    def _fail(self, message: str) -> None:
        raise self.integrity_error("owner content index: " + message)

    def _load(self, digest: str, kind: str, scope: DirectoryKey) -> _Node:
        node = self._new.get(digest) or self._cache.get(digest)
        if node is None:
            try:
                row = self.connection.execute(
                    "SELECT node_kind, node_json FROM owner_content_index_node WHERE node_digest = ?",
                    (digest,),
                ).fetchone()
                self.node_reads += 1
                if row is None:
                    self._fail("authenticated path references an absent node")
                value = loads_strict_json_object(row[1])
                if set(value) != {
                    "domain", "profile", "kind", "scope", "key", "value",
                    "left", "right", "height", "count",
                }:
                    raise ValueError("node has unknown fields")
                if (value["domain"] != _DOMAIN or value["profile"] != self.profile_digest
                        or value["kind"] != row[0] or value["kind"] not in ("directory", "posting")
                        or not isinstance(value["scope"], list) or not isinstance(value["key"], list)
                        or not isinstance(value["value"], Mapping)):
                    raise ValueError("node domain, encoding or digest is invalid")
                encoded = canonical_json_bytes(value)
                if (hashlib.sha256(encoded).hexdigest() != digest
                        or encoded.decode("utf-8") != row[1]):
                    raise ValueError("node domain, encoding or digest is invalid")
                node = _Node(digest, value["kind"], tuple(value["scope"]), tuple(value["key"]),
                             value["value"], value["left"], value["right"], value["height"], value["count"])
                self._validate_node(node)
            except (ValueError, TypeError, KeyError, IndexError, UnicodeError, sqlite3.Error) as exc:
                self._fail("node cannot be authenticated: " + str(exc))
            self._cache[digest] = node
            if len(self._cache) > 512:
                self._cache.popitem(last=False)
        elif digest in self._cache:
            self._cache.move_to_end(digest)
        if node.kind != kind or node.scope != scope:
            self._fail("node is bound to another tree scope")
        return node

    def _validate_node(self, node: _Node, *, balanced: bool = True) -> None:
        try:
            if node.kind == "directory":
                if node.scope:
                    raise ValueError("directory node has a posting scope")
                _validate_directory_key(node.key)
                if (set(node.value) != {"root_digest", "entry_count"}
                        or not _digest(node.value["root_digest"])
                        or not _integer(node.value["entry_count"], 1)):
                    raise ValueError("directory value has invalid posting commitment")
            elif node.kind == "posting":
                _validate_directory_key(node.scope)
                _validate_posting_value(node.key, node.value, node.scope)
            else:
                raise ValueError("unknown node kind")
            for child in (node.left, node.right):
                if child is not None and (
                    not isinstance(child, Mapping) or set(child) != {"digest", "height", "count"}
                    or not _digest(child["digest"]) or not _integer(child["height"], 1)
                    or not _integer(child["count"], 1)
                ):
                    raise ValueError("child commitment is invalid")
            left_height = 0 if node.left is None else node.left["height"]
            right_height = 0 if node.right is None else node.right["height"]
            count = 1 + (0 if node.left is None else node.left["count"]) + (0 if node.right is None else node.right["count"])
            if (not _integer(node.height, 1) or not _integer(node.count, 1)
                    or node.height != 1 + max(left_height, right_height) or node.count != count
                    or (balanced and abs(left_height - right_height) > 1)):
                raise ValueError("node height, balance or cardinality is invalid")
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            self._fail(str(exc))

    def _checked(
        self, digest: str, kind: str, scope: DirectoryKey,
        lower: tuple[Any, ...] | None = None, upper: tuple[Any, ...] | None = None,
    ) -> _Node:
        node = self._load(digest, kind, scope)
        if ((lower is not None and node.key <= lower) or (upper is not None and node.key >= upper)):
            self._fail("path violates inherited key bounds")
        for child, left in ((node.left, True), (node.right, False)):
            if child is not None:
                other = self._load(child["digest"], kind, scope)
                if (other.height != child["height"] or other.count != child["count"]
                        or (left and other.key >= node.key) or (not left and other.key <= node.key)
                        or (lower is not None and other.key <= lower)
                        or (upper is not None and other.key >= upper)):
                    self._fail("child summary or key order is invalid")
        return node

    def _summary(self, digest: str | None, kind: str, scope: DirectoryKey) -> Mapping[str, Any] | None:
        if digest is None:
            return None
        node = self._load(digest, kind, scope)
        return {"digest": digest, "height": node.height, "count": node.count}

    @staticmethod
    def _node_references(node: _Node) -> Iterator[str]:
        for child in (node.left, node.right):
            if child is not None:
                yield child["digest"]
        if node.kind == "directory":
            yield node.value["root_digest"]

    def _retain(self, digest: str | None) -> None:
        if digest is not None:
            self._new_references[digest] = self._new_references.get(digest, 0) + 1
            self._unreferenced_new.discard(digest)

    def _release(self, digest: str | None) -> None:
        if digest is None:
            return
        count = self._new_references.get(digest, 0)
        if count < 1:
            self._fail("staged node lost its incoming reference")
        if count > 1:
            self._new_references[digest] = count - 1
        else:
            del self._new_references[digest]
            if digest in self._new:
                self._unreferenced_new.add(digest)

    def _reclaim_unreferenced(self) -> None:
        # Called only after both tree replacements finish. Recursive _set and
        # AVL rotations may still need their unadopted intermediate nodes.
        while self._unreferenced_new:
            digest = self._unreferenced_new.pop()
            node = self._new.pop(digest)
            for child in self._node_references(node):
                self._release(child)

    def _replace_root(self, digest: str | None) -> None:
        self._retain(digest)
        self._release(self.root_digest)
        self.root_digest = digest
        self._reclaim_unreferenced()

    def _make(
        self, kind: str, scope: DirectoryKey, key: tuple[Any, ...], value: Mapping[str, Any],
        left: str | None, right: str | None,
    ) -> _Node:
        ls, rs = self._summary(left, kind, scope), self._summary(right, kind, scope)
        body = {
            "domain": _DOMAIN, "profile": self.profile_digest, "kind": kind,
            "scope": list(scope), "key": list(key), "value": dict(value),
            "left": ls, "right": rs,
            "height": 1 + max(0 if ls is None else ls["height"], 0 if rs is None else rs["height"]),
            "count": 1 + (0 if ls is None else ls["count"]) + (0 if rs is None else rs["count"]),
        }
        # Round-trip isolates caller-owned mutable values from content addressing.
        encoded = canonical_json_bytes(body)
        body = loads_strict_json_object(encoded)
        node = _Node(hashlib.sha256(encoded).hexdigest(), kind, scope, key, body["value"], ls, rs, body["height"], body["count"])
        self._validate_node(node, balanced=False)
        previous = self._new.get(node.digest)
        if previous is not None:
            if previous != node:
                self._fail("content-address collision changed a node")
            return previous
        self._new[node.digest] = node
        if node.digest not in self._new_references:
            self._unreferenced_new.add(node.digest)
        for child in self._node_references(node):
            self._retain(child)
        return node

    @staticmethod
    def _child(node: _Node, side: str) -> str | None:
        value = node.left if side == "left" else node.right
        return None if value is None else value["digest"]

    def _copy(self, node: _Node, *, left: Any = ..., right: Any = ...) -> _Node:
        return self._make(node.kind, node.scope, node.key, node.value,
                          self._child(node, "left") if left is ... else left,
                          self._child(node, "right") if right is ... else right)

    def _rotate(self, node: _Node, *, left: bool) -> _Node:
        pivot_digest = self._child(node, "right" if left else "left")
        if pivot_digest is None:
            self._fail("AVL rotation lacks a pivot")
        pivot = self._load(pivot_digest, node.kind, node.scope)
        if left:
            moved = self._copy(node, right=self._child(pivot, "left"))
            return self._copy(pivot, left=moved.digest)
        moved = self._copy(node, left=self._child(pivot, "right"))
        return self._copy(pivot, right=moved.digest)

    def _balance(self, node: _Node) -> _Node:
        lh = 0 if node.left is None else node.left["height"]
        rh = 0 if node.right is None else node.right["height"]
        if lh - rh > 1:
            child = self._load(node.left["digest"], node.kind, node.scope)
            if (0 if child.left is None else child.left["height"]) < (0 if child.right is None else child.right["height"]):
                node = self._copy(node, left=self._rotate(child, left=True).digest)
            return self._rotate(node, left=False)
        if rh - lh > 1:
            child = self._load(node.right["digest"], node.kind, node.scope)
            if (0 if child.right is None else child.right["height"]) < (0 if child.left is None else child.left["height"]):
                node = self._copy(node, right=self._rotate(child, left=False).digest)
            return self._rotate(node, left=True)
        return node

    def _lookup(self, root: str | None, kind: str, scope: DirectoryKey, key: tuple[Any, ...]) -> _Node | None:
        lower = upper = None
        while root is not None:
            node = self._checked(root, kind, scope, lower, upper)
            if node.key == key:
                return node
            if key < node.key:
                upper, root = node.key, self._child(node, "left")
            else:
                lower, root = node.key, self._child(node, "right")
        return None

    def _set(
        self, root: str | None, kind: str, scope: DirectoryKey,
        key: tuple[Any, ...], value: Mapping[str, Any] | None,
        lower: tuple[Any, ...] | None = None, upper: tuple[Any, ...] | None = None,
    ) -> str | None:
        if root is None:
            return None if value is None else self._make(kind, scope, key, value, None, None).digest
        node = self._checked(root, kind, scope, lower, upper)
        if key < node.key:
            result = self._copy(node, left=self._set(self._child(node, "left"), kind, scope, key, value, lower, node.key))
        elif key > node.key:
            result = self._copy(node, right=self._set(self._child(node, "right"), kind, scope, key, value, node.key, upper))
        elif value is not None:
            if node.value == value:
                return node.digest
            result = self._make(kind, scope, key, value, self._child(node, "left"), self._child(node, "right"))
        elif node.left is None or node.right is None:
            return self._child(node, "right" if node.left is None else "left")
        else:
            successor = next(self._walk(self._child(node, "right"), kind, scope, lower=node.key, upper=upper))
            right = self._set(self._child(node, "right"), kind, scope, successor.key, None, node.key, upper)
            result = self._make(kind, scope, successor.key, successor.value, self._child(node, "left"), right)
        return self._balance(result).digest

    def _walk(
        self, root: str | None, kind: str, scope: DirectoryKey,
        *, after: tuple[Any, ...] | None = None,
        lower: tuple[Any, ...] | None = None, upper: tuple[Any, ...] | None = None,
    ) -> Iterator[_Node]:
        if root is None:
            return
        node = self._checked(root, kind, scope, lower, upper)
        if after is None or after < node.key:
            yield from self._walk(self._child(node, "left"), kind, scope, after=after, lower=lower, upper=node.key)
            yield node
        yield from self._walk(self._child(node, "right"), kind, scope, after=after, lower=node.key, upper=upper)

    def apply_entries(
        self, *, additions: Iterable[tuple[DirectoryKey, Posting]] = (),
        removals: Iterable[tuple[DirectoryKey, Posting]] = (),
    ) -> None:
        """Path-copy changed entries; strict preimages reject missing/corrupt deltas.

        The owning transaction must discard this instance after an exception.
        No SQL writes occur until persist. Retained/current scope is explicit;
        a current-head removal never implicitly removes retained membership.
        """
        for remove, entries in ((True, removals), (False, additions)):
            for directory, posting in entries:
                _validate_directory_key(directory)
                value = posting.to_mapping()
                _validate_posting_value(posting.key, value, directory)
                entry = self._lookup(self.root_digest, "directory", (), directory)
                root = None if entry is None else entry.value["root_digest"]
                if entry is not None:
                    observed_root = self._checked(root, "posting", directory)
                    if observed_root.count != entry.value["entry_count"]:
                        self._fail("posting root cardinality differs from directory")
                previous = self._lookup(root, "posting", directory, posting.key)
                if remove:
                    if previous is None or previous.value != value:
                        self._fail("removal differs from the authenticated posting preimage")
                elif previous is not None:
                    if previous.value != value:
                        self._fail("posting replacement requires its exact removal preimage")
                    continue
                updated = self._set(root, "posting", directory, posting.key, None if remove else value)
                next_value = None if updated is None else {
                    "root_digest": updated, "entry_count": self._load(updated, "posting", directory).count,
                }
                self._replace_root(self._set(self.root_digest, "directory", (), directory, next_value))
                self.entry_count = 0 if self.root_digest is None else self._load(self.root_digest, "directory", ()).count

    def descriptor(self) -> dict[str, Any]:
        return {
            "contract_version": 1, "projection_profile_digest": self.profile_digest,
            "root_digest": self._empty if self.root_digest is None else self.root_digest,
            "entry_count": self.entry_count,
        }

    def _write_node(self, node: _Node) -> None:
        """Append one validated final node with the unchanged collision rule."""
        encoded = canonical_json_bytes(node.body(self.profile_digest)).decode("utf-8")
        existing = self.connection.execute(
            "SELECT node_kind, node_json FROM owner_content_index_node WHERE node_digest = ?", (node.digest,),
        ).fetchone()
        self.node_reads += 1
        if existing is not None:
            if tuple(existing) != (node.kind, encoded):
                self._fail("existing content-addressed row differs from new node")
            return
        self.connection.execute(
            "INSERT INTO owner_content_index_node (node_digest,node_kind,node_json) VALUES (?,?,?)",
            (node.digest, node.kind, encoded),
        )
        self.nodes_written += 1

    def bootstrap(self, entries: _SortedEntries) -> dict[str, Any]:
        """Build only final balanced nodes from the explicit offline sort.

        New bootstrap roots need not reproduce incremental insertion shape.
        Stored codecs, hashes and ordinary mutation/read behavior are unchanged.
        Construction holds logarithmic recursion summaries and one streamed
        value per active level, not the final graph in the mutation arena. On
        failure the Store owner must roll back its existing transaction.
        """
        if not self.connection.in_transaction:
            self._fail("bootstrap requires the Store caller transaction")
        if self.root_digest is not None or self._new or self.entry_count:
            self._fail("bootstrap requires an empty index view")

        def build(
            count: int, values: Iterator[tuple[tuple[Any, ...], Mapping[str, Any]]],
            kind: str, scope: DirectoryKey,
        ) -> Mapping[str, Any] | None:
            if not count:
                return None
            left_count = count // 2
            left = build(left_count, values, kind, scope)
            try:
                key, value = next(values)
            except StopIteration:
                self._fail("bootstrap sorted stream ended before its count")
            right = build(count - left_count - 1, values, kind, scope)
            height = 1 + max(0 if left is None else left["height"], 0 if right is None else right["height"])
            body = {
                "domain": _DOMAIN, "profile": self.profile_digest, "kind": kind,
                "scope": list(scope), "key": list(key), "value": dict(value),
                "left": left, "right": right, "height": height, "count": count,
            }
            node = _Node(_hash(body), kind, scope, key, value, left, right, height, count)
            self._validate_node(node)
            self._write_node(node)
            return {"digest": node.digest, "height": height, "count": count}

        def directories() -> Iterator[tuple[DirectoryKey, Mapping[str, Any]]]:
            for directory, count in entries.groups():
                values = entries._values(directory)
                root = build(count, values, "posting", directory)
                if root is None or next(values, None) is not None:
                    self._fail("bootstrap posting stream differs from its count")
                yield directory, {"root_digest": root["digest"], "entry_count": count}

        values = directories()
        count = entries.directory_count
        root = build(count, values, "directory", ())
        if next(values, None) is not None:
            self._fail("bootstrap directory stream differs from its count")
        self.root_digest = None if root is None else str(root["digest"])
        self.entry_count = count
        self._retain(self.root_digest)
        return self.descriptor()

    def persist(self) -> dict[str, Any]:
        """Append reachable new nodes within the caller's existing transaction."""
        seen: set[str] = set()

        def write(digest: str | None) -> None:
            if digest is None or digest in seen or digest not in self._new:
                return
            seen.add(digest)
            node = self._new[digest]
            self._validate_node(node)
            write(self._child(node, "left"))
            write(self._child(node, "right"))
            if node.kind == "directory":
                write(node.value["root_digest"])
            self._write_node(node)

        write(self.root_digest)
        return self.descriptor()

    def postings(self, directory_key: DirectoryKey, *, after: PostingKey | None = None) -> Iterator[Posting]:
        _validate_directory_key(directory_key)
        entry = self._lookup(self.root_digest, "directory", (), directory_key)
        if entry is None:
            return
        root = self._checked(entry.value["root_digest"], "posting", directory_key)
        if root.count != entry.value["entry_count"]:
            self._fail("posting cardinality differs from directory commitment")
        for node in self._walk(root.digest, "posting", directory_key, after=after):
            yield _posting_from_value(node.key, node.value, directory_key)

    def posting(self, directory_key: DirectoryKey, key: PostingKey) -> Posting | None:
        _validate_directory_key(directory_key)
        entry = self._lookup(self.root_digest, "directory", (), directory_key)
        if entry is None:
            return None
        root = self._checked(entry.value["root_digest"], "posting", directory_key)
        if root.count != entry.value["entry_count"]:
            self._fail("posting cardinality differs from directory commitment")
        node = self._lookup(root.digest, "posting", directory_key, key)
        return None if node is None else _posting_from_value(node.key, node.value, directory_key)

    def search_field(
        self, directory_prefix: Sequence[str], query: str, *, after: PostingKey | None = None,
        origin_commit_at_most: int | None = None,
    ) -> Iterator[Posting]:
        """Intersect positions before owner-body reads; caller verifies exact bodies.

        Select the smallest authenticated gram posting tree, then perform keyed
        probes of the remaining grams. Work is proportional to selectivity and
        positions; it is not independent of the matching posting population.
        """
        normalized = query.casefold()
        if not normalized:
            raise ValueError("empty lexical query requires the explicit owner_inventory route")
        if origin_commit_at_most is not None and not _integer(origin_commit_at_most):
            raise ValueError("origin cut must be a nonnegative integer")
        width = min(3, len(normalized))
        offsets: dict[str, list[int]] = {}
        for offset in range(len(normalized) - width + 1):
            offsets.setdefault(normalized[offset:offset + width], []).append(offset)
        bindings: list[tuple[int, DirectoryKey]] = []
        absent = False
        for gram in offsets:
            directory = tuple(directory_prefix) + (gram,)
            _validate_directory_key(directory)
            entry = self._lookup(self.root_digest, "directory", (), directory)
            if entry is None:
                absent = True
            else:
                root = self._checked(entry.value["root_digest"], "posting", directory)
                if root.count != entry.value["entry_count"]:
                    self._fail("query posting cardinality differs from directory")
                bindings.append((root.count, directory))
        if absent:
            return
        _, base = min(bindings)
        for candidate in self.postings(base, after=after):
            if origin_commit_at_most is not None and candidate.origin_commit > origin_commit_at_most:
                continue
            starts: set[int] | None = None
            for _, directory in bindings:
                posting = candidate if directory == base else self.posting(directory, candidate.key)
                if posting is None:
                    starts = set()
                    break
                if (posting.reference != candidate.reference or posting.payload_digest != candidate.payload_digest
                        or posting.origin_commit != candidate.origin_commit
                        or posting.source_origin_commit != candidate.source_origin_commit
                        or posting.field_length != candidate.field_length or posting.metadata != candidate.metadata):
                    self._fail("grams disagree about their exact source projection")
                for offset in offsets[directory[-1]]:
                    aligned = {position - offset for position in posting.positions if position >= offset}
                    starts = aligned if starts is None else starts.intersection(aligned)
                    if not starts:
                        break
                if not starts:
                    break
            if starts:
                yield candidate

    @staticmethod
    def page(values: Iterable[Posting], limit: int) -> tuple[tuple[Posting, ...], bool]:
        if not _integer(limit, 1):
            raise ValueError("page limit must be a positive integer")
        iterator = iter(values)
        result: list[Posting] = []
        for _ in range(limit):
            value = next(iterator, None)
            if value is None:
                return tuple(result), False
            result.append(value)
        return tuple(result), next(iterator, None) is not None

    def iter_entries(self) -> Iterator[tuple[DirectoryKey, Posting]]:
        """Explicit audit/bootstrap traversal, never an ordinary query fallback."""
        for directory in self._walk(self.root_digest, "directory", ()):
            for posting in self.postings(directory.key):
                yield directory.key, posting

    def verify_full(self) -> dict[str, int]:
        """Authenticate complete reachable graphs, separately from source derivation."""
        directory_count = posting_count = 0
        for directory in self._walk(self.root_digest, "directory", ()):
            directory_count += 1
            count = sum(1 for _ in self.postings(directory.key))
            if count != directory.value["entry_count"]:
                self._fail("full audit posting count differs from commitment")
            posting_count += count
        if directory_count != self.entry_count:
            self._fail("full audit directory count differs from descriptor")
        return {"directory_entries": directory_count, "posting_entries": posting_count}
