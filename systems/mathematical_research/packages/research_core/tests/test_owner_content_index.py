from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import unittest
from contextlib import closing
from itertools import chain, pairwise
from dataclasses import dataclass, replace
from enum import Enum, IntEnum, StrEnum
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest import mock


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import owner_content_index as index_module  # noqa: E402
from research_core import owner_content_pages as pages_module  # noqa: E402
from research_core import json_support as json_module  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402


PROFILE = hashlib.sha256(b"owner-content-index-unit-fixture").hexdigest()
PROJECT = "project.rh"
MISSION = "mission.index-fixture"


_native_json_bytes = pages_module._native_json_bytes


def _full_key_compact_profile(engine, kind, item):
    """Frozen pre-reuse profile arithmetic, independent measurement control."""
    leaf = kind == "range-cell"
    if not isinstance(item, dict) or set(item) != ({"key", "value"} if leaf else engine._SUMMARY):
        raise engine.integrity_error("owner content pages: compact input shape differs")
    keys = [engine._page_key(item["key"])] if leaf else [engine._page_key(item[name]) for name in ("first", "last")]
    suffix_sizes, prefix_sizes = [], None
    for key in keys:
        lengths = [len(pages_module.canonical_json_bytes(part)) for part in key]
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
    static = (3 + len(pages_module.canonical_json_bytes(item["value"])) if leaf else
              8 + sum(len(pages_module.canonical_json_bytes(item[name])) for name in engine._CHILD_FIELDS if name not in {"first", "last"}))
    costs = [static + sum(sizes[width] for sizes in suffix_sizes)
             for width in range(min(map(len, keys)) + 1)]
    prefix = keys[0]
    for key in keys[1:]:
        prefix = engine._common_key_prefix(prefix, key)
    return SimpleNamespace(prefix=prefix, prefix_sizes=prefix_sizes, costs=costs)


def _reference_compact_state(engine, kind, state, profile):
    """Original per-width sum, retained as an independent packing oracle."""
    if state is None:
        count, prefix, sizes, costs = 1, profile.prefix, profile.prefix_sizes, profile.costs
    else:
        count = state.count + 1
        prefix = engine._common_key_prefix(state.prefix, profile.prefix)
        sizes = state.prefix_sizes
        costs = [a + b for a, b in zip(state.costs, profile.costs)]
    field = "entries" if kind == "range-cell" else "children"
    # Fixed JSON punctuation plus additive row/suffix lengths. No complete
    # candidate page is re-serialized on append or on each possible split.
    base = len('{"key_prefix":[],"' + field + '":[]}')
    size = base + sizes[len(prefix)] - 2 + costs[len(prefix)] + count - 1
    return SimpleNamespace(count=count, prefix=prefix, prefix_sizes=sizes, costs=costs, size=size)


class IndexIntegrityError(ValueError):
    pass


class _PageObjectFixture(pages_module.PageObjectStore):
    """Bind the production object store to an isolated in-memory table."""

    def __init__(self, connection):
        connection.execute(
            "CREATE TABLE packed_posting_experiment (digest TEXT PRIMARY KEY, kind TEXT, body TEXT)"
        )
        super().__init__(connection, profile_sha256=PROFILE, integrity_error=IndexIntegrityError,
                         table="packed_posting_experiment", digest_column="digest",
                         kind_column="kind", body_column="body",
                         domain="rh.test.packed-posting-discriminator.v1")


class OwnerContentIndexTests(unittest.TestCase):
    """Private access-graph checks, not Store publication or source-custody proof."""

    def _native_json_guards(self):
        """Native encoding preserves bytes; provenance never broadens its input."""
        for value in (None, False, True, 0, 2 ** 80, -0.0, 1.25, "Σ"):
            with mock.patch.object(json_module, "is_dataclass",
                    side_effect=AssertionError("builtin scalar entered domain normalization")):
                self.assertIs(json_module.json_compatible(value), value)

        class DomainKind(Enum):
            LABEL = "Σ"

        class Number(IntEnum):
            ONE = 1

        class Text(StrEnum):
            LABEL = "Σ"

        @dataclass
        class DomainRecord:
            label: object
            members: object

        @dataclass
        class TaggedInt(int):
            tag: int

        class NumberSubclass(int):
            pass

        class TextSubclass(str):
            pass

        domain_pairs = (
            (DomainKind.LABEL, "Σ"), (Number.ONE, 1), (Text.LABEL, "Σ"),
            (TaggedInt(7), {"tag": 7}), ({"β", "α"}, ["α", "β"]),
            (frozenset({2, 10}), [10, 2]),
            (DomainRecord(DomainKind.LABEL, frozenset({2, 10})),
             {"label": "Σ", "members": [10, 2]}),
        )
        for value, expected in domain_pairs:
            actual = json_module.json_compatible(value)
            self.assertIs(type(actual), type(expected))
            self.assertEqual(actual, expected)
            self.assertEqual(canonical_json_bytes(value), _native_json_bytes(expected))
        for value in (NumberSubclass(7), TextSubclass("Σ")):
            self.assertIs(json_module.json_compatible(value), value)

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
            packed = _PageObjectFixture(connection)
            for compact in (False, True):
                engine = pages_module.PageTree(packed, compact_page_keys=compact)
                scope = engine._OVERFLOW
                with engine._operation():
                    root = engine._tree(scope, [(("native-provenance", 1), {"chunk": domain})])
                    with mock.patch.object(pages_module, "_native_json_bytes",
                            side_effect=AssertionError("pending domain body entered native encoder")):
                        pending = engine._node(root, scope, children=False)
                        self.assertFalse(engine._object(root["digest"], root["kind"]).native_json)
                        engine._commit(root)
                    expected = canonical_json_bytes(pending)
                with engine._operation(), mock.patch.object(pages_module, "canonical_json_bytes",
                        side_effect=AssertionError("strict decoded body was domain-normalized")):
                    observed = engine._node(root, scope, children=False)
                    self.assertTrue(engine._object(root["digest"], root["kind"]).native_json)
                    self.assertEqual(_native_json_bytes(observed), expected)

            # Reuse only the normalized representation for encoding; pending
            # domain values and the original canonical full-body route agree.
            engine = pages_module.PageTree(packed, compact_page_keys=True)
            cases = [value for value, _expected in domain_pairs] + [domain,
                {True: ("Σ", -0.0, 2 ** 80)}, NumberSubclass(7), TextSubclass("Σ")]
            for value in cases:
                with self.subTest(sealed_domain=type(value).__name__), engine._operation():
                    items = [{"key": ["sealed-domain", 1], "value": {"inline": {"chunk": value}}}]
                    root = engine._seal(engine._OVERFLOW, "range-cell", items)
                    pending = engine._pending[root["digest"]]
                    body, raw, references = pending
                    self.assertIs(body["entries"][0][1]["inline"]["chunk"], value)
                    self.assertEqual(raw, canonical_json_bytes(body))
                    self.assertEqual(root["digest"], hashlib.sha256(raw).hexdigest())
                    self.assertFalse(engine._object(root["digest"], root["kind"]).native_json)
                    original_write = engine._write
                    def full_body(kind, references=(), *, _normalized_page=None, **payload):
                        return original_write(kind, references, **payload)
                    with mock.patch.object(engine, "_write", new=full_body):
                        self.assertEqual(engine._seal(engine._OVERFLOW, "range-cell", items), root)
                    self.assertEqual(engine._pending[root["digest"]][1:], pending[1:])
                    engine._pending[root["digest"]] = (body, b"different staged bytes", references)
                    with self.assertRaisesRegex(IndexIntegrityError, "staged object collision"):
                        engine._seal(engine._OVERFLOW, "range-cell", items)
                    engine._pending[root["digest"]] = pending
            for invalid in (float("nan"), float("inf"), "\ud800"):
                with engine._operation(), self.assertRaises((ValueError, UnicodeEncodeError)):
                    engine._seal(engine._OVERFLOW, "range-cell",
                        [{"key": ["invalid"], "value": {"inline": {"chunk": invalid}}}])
            with engine._operation():
                items = [{"key": ["metadata"], "value": {"inline": {"chunk": "Σ"}}}]
                payload, used, normalized = engine._compact_payload("range-cell", items)
                digest = engine._write("range-cell", _normalized_page=normalized,
                    metadata=domain, used_bytes=used, **payload)
                body, raw, _references = engine._pending[digest]
                self.assertIs(body["metadata"], domain)
                self.assertEqual(raw, canonical_json_bytes(body))

            value = {"qualification": "Straße Σ", "count": 2 ** 80, "present": True}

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
        with closing(sqlite3.connect(":memory:")) as connection:
            packed = _PageObjectFixture(connection)
            plain = pages_module.PageTree(packed, page_bytes=1024, compact_page_keys=False)
            compact = pages_module.PageTree(packed, page_bytes=1024, compact_page_keys=True)
            scope = compact._OVERFLOW  # Generic value leaves need no source links.
            keys = [(), ("a",), ("a", ""), ("a", "Straße", 2), ("a", "İ", 0),
                    ("a", "quoted\"\\\n", 7),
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
            # A batch preserves every point lookup, including absent keys,
            # while visiting shared path prefixes only once. Count structural
            # visits, not elapsed-time thresholds or warm-cache luck.
            lookup_keys = [key for key, _value in values] + [("missing",), ("zzzz",)]
            with compact._operation(), mock.patch.object(compact, "_node", wraps=compact._node) as nodes:
                point_values = {key: compact._get(root, scope, key) for key in lookup_keys}
                point_visits = nodes.call_count
            with compact._operation(), mock.patch.object(compact, "_node", wraps=compact._node) as nodes:
                batch_values = compact._get_many(root, scope, lookup_keys)
                batch_visits = nodes.call_count
            self.assertEqual(batch_values, point_values)
            self.assertLess(batch_visits, point_visits)
            self.assertIsNone(batch_values[("missing",)])
            with compact._operation():
                fault_child = compact._node(root, scope)["children"][-1]["digest"]
            connection.execute("SAVEPOINT batched_read_fault")
            try:
                connection.execute("DELETE FROM packed_posting_experiment WHERE digest=?", (fault_child,))
                with compact._operation(), self.assertRaises(IndexIntegrityError):
                    compact._get_many(root, scope, [lookup_keys[-1]])
            finally:
                connection.execute("ROLLBACK TO batched_read_fault")
                connection.execute("RELEASE batched_read_fault")
            with compact._operation(), self.assertRaises(IndexIntegrityError):
                compact._get_many(root, ("wrong-scope",), [lookup_keys[0]])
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
            def profile_rows(kind, items, *, reuse):
                previous_key_lengths, scalar_calls = [], 0
                def encoded(value):
                    nonlocal scalar_calls
                    scalar_calls += int(type(value) in (str, int))
                    return original_canonical(value)
                with mock.patch.object(pages_module, "canonical_json_bytes", new=encoded):
                    profiles = [(compact._compact_profile(kind, item,
                        previous_key_lengths=previous_key_lengths) if reuse else
                        _full_key_compact_profile(compact, kind, item)) for item in items]
                state, widths = None, []
                for profile in profiles:
                    state = (compact._compact_state(kind, state, profile) if reuse else
                             _reference_compact_state(compact, kind, state, profile))
                    widths.append((state.prefix, state.size))
                return widths, scalar_calls

            def equal_profiles(kind, items):
                reference, full_calls = profile_rows(kind, items, reuse=False)
                reused, reused_calls = profile_rows(kind, items, reuse=True)
                self.assertEqual(reused, reference)
                self.assertLess(reused_calls, full_calls)

            # Same arithmetic in either direction and across empty/short keys;
            # only actual typed-equal scalar prefixes can avoid serialization.
            equal_profiles("range-cell", leaf_items)
            equal_profiles("range-cell", list(reversed(leaf_items)))
            # One or both fences can end exactly at the common prefix. That
            # affects the separating comma in every compressed key independently.
            key = ['quoted"\\', 'λ\n', 1]
            cuts = [key, key + ['é'], key + ['e\u0301'], key + [2], []]
            equal_profiles("range-cell", [
                {"key": parts, "value": {"inline": {"weights": [-0.0, 1e-7]}}}
                for parts in cuts
            ])
            fences = [
                {"digest": "a" * 64, "kind": "range-cell", "count": 1, "height": 0,
                 "used_bytes": 128, "first": first, "last": last}
                for first, last in ((cuts[0], cuts[0]), (cuts[0], cuts[1]),
                                    (cuts[2], cuts[3]), (cuts[4], cuts[0]))
            ]
            equal_profiles("range-branch", fences)
            equal_profiles("range-branch", list(reversed(fences)))
            previous_key_lengths = []
            compact._compact_profile("range-cell", {"key": ["same", 1], "value": {"inline": 0}},
                                     previous_key_lengths=previous_key_lengths)
            for invalid in (["same", True], ["same", 1.0], ["same", -1], ["same", None]):
                with self.assertRaisesRegex(IndexIntegrityError, "components"):
                    compact._compact_profile("range-cell", {"key": invalid, "value": {"inline": 0}},
                                             previous_key_lengths=previous_key_lengths)
            with self.assertRaises(UnicodeEncodeError):
                compact._compact_profile("range-cell", {"key": ["same", "\ud800"], "value": {"inline": 0}},
                                         previous_key_lengths=previous_key_lengths)

            def no_whole_page_encode(value):
                if isinstance(value, list) or (isinstance(value, dict) and set(value) & {"entries", "children", "key_prefix"}):
                    raise AssertionError("packing re-encoded a complete candidate page")
                return original_canonical(value)
            with mock.patch.object(pages_module, "canonical_json_bytes", new=no_whole_page_encode):
                groups = list(compact._page_groups(leaf_items, "range-cell", prepared=True))
            for group, state in groups:
                with mock.patch.object(compact, "_compact_profile", side_effect=AssertionError("reprofiled finalized page")):
                    payload, used, normalized = compact._compact_payload("range-cell", group, prepared=state)
                    with compact._operation():
                        compact._seal(scope, "range-cell", group, prepared=state)
                self.assertEqual(used, len(canonical_json_bytes(payload)))
                self.assertEqual(_native_json_bytes(normalized), canonical_json_bytes(payload))
                self.assertLessEqual(used, compact.page_bytes)
                with self.assertRaisesRegex(IndexIntegrityError, "size accounting"):
                    compact._compact_payload("range-cell", group,
                        prepared=state._replace(size=state.size + 1))
            with compact._operation():
                logical = compact._node(root, scope, children=False)
                equal_profiles("range-branch", logical["children"])
                with self.assertRaisesRegex(IndexIntegrityError, "components"):
                    compact._compact_profile("range-branch",
                        {**logical["children"][0], "last": ["same", True]},
                        previous_key_lengths=previous_key_lengths)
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

    def _compact_logical_size_guards(self):
        """Exact old full encoding remains the cache-charge oracle."""
        with closing(sqlite3.connect(":memory:")) as connection:
            packed = _PageObjectFixture(connection)
            engine = pages_module.PageTree(packed, page_bytes=512, compact_page_keys=True)
            scope = engine._OVERFLOW
            cases = [[], [((), {"chunk": "empty key"})],
                [(("Straße\n\\\"Σ", 2 ** 80), {"chunk": "İ\t", "negative": -123})],
                [((number,), {"chunk": "no common prefix", "ordinal": number}) for number in range(12)],
                [(("prefix",), {"chunk": "empty suffix"}),
                 (("prefix", 0), {"chunk": "nonempty suffix"})],
                [(("shared\n\\\"Σ", 2 ** 80, number),
                  {"chunk": "Straße İ ζ\t", "nested": [None, True, -number, {"x": "a\\b"}]})
                 for number in range(96)]]
            checked_kinds = set()
            for entries in cases:
                # Constructed pending bodies can still hold domain mappings.
                # They must not reach arithmetic based on persisted raw size.
                with engine._operation(), mock.patch.object(engine, "_compact_logical_size",
                        side_effect=AssertionError("pending body entered decoded accounting")):
                    root = engine._tree(scope, entries)
                    engine._node(root, scope)
                    engine._commit(root)
                original_rows = connection.execute(
                    "SELECT digest,kind,body FROM packed_posting_experiment ORDER BY digest").fetchall()
                observations = []
                for byte_limit in (2 * 1024 * 1024, 400):
                    for full_encoding in (True, False):
                        packed.node_reads = 0
                        reader = pages_module.PageTree(packed, page_bytes=512, compact_page_keys=True,
                            cache_items_limit=3, cache_bytes_limit=byte_limit)
                        original_size = reader._compact_logical_size
                        charges = []
                        def size(body, logical, physical_size, *, encode_size):
                            actual = original_size(body, logical, physical_size, encode_size=encode_size)
                            expected = len(encode_size(logical))
                            self.assertEqual(actual, expected)
                            self.assertEqual(physical_size, len(encode_size(body)))
                            checked_kinds.add(body["kind"])
                            charges.append(actual)
                            return expected if full_encoding else actual
                        with reader._operation(), mock.patch.object(reader, "_compact_logical_size", new=size):
                            self.assertEqual(list(reader._items(root, scope)), entries)
                            for key, (record, _charge) in reader._cache.items():
                                if key[0] == "object" and record.logical_body is not None:
                                    self.assertEqual(record.cache_size, len(canonical_json_bytes(record.body))
                                        + len(canonical_json_bytes(record.logical_body)) + reader._VALIDATION_FLAG_BYTES)
                        observations.append((packed.node_reads, charges, reader.peak_cache_items, reader.peak_cache_bytes))
                        self.assertGreater(packed.node_reads, 0)
                        self.assertEqual((reader._cache, reader._pending, reader._depth), ({}, {}, 0))
                        self.assertLessEqual(reader.peak_cache_bytes, byte_limit)
                    # Every load, charge and eviction-driving peak agrees with
                    # full encoding, including an over-budget expanded view.
                    reference, candidate = observations[-2:]
                    self.assertEqual(reference, candidate)
                self.assertEqual(connection.execute(
                    "SELECT digest,kind,body FROM packed_posting_experiment ORDER BY digest").fetchall(), original_rows)
            self.assertEqual(checked_kinds, {"range-cell", "range-branch"})

    def test_compact_page_key_codec_guards(self):
        self._native_json_guards()
        self._compact_page_guards()
        self._compact_logical_size_guards()
        self._production_page_owner_guards()
        self._physical_storage_codec_guards()

    def test_membership_page_packing_matches_general_codec(self):
        engine = self._view()._engine
        keys = [["前", 'quote"\\line\n'], ["前", 'quote"\\line\n', 2], ["前", 'quote"\\line\n', 2 ** 65]]
        rows = [{"key": key, "value": {"inline": {"present": n != 1}}} for n, key in enumerate(keys)]

        def packed(scope, items, budget, *, general):
            with engine.operation(), mock.patch.object(engine, "page_bytes", budget), mock.patch.object(
                    engine, "_page_groups", wraps=engine._page_groups) as groups:
                roots = (pages_module.PageTree._pack(engine, scope, "range-cell", items)
                         if general else engine._pack(scope, "range-cell", items))
                objects = {digest: (raw, edges) for digest, (_body, raw, edges) in engine._pending.items()}
                return (roots, objects), groups.called

        for name in ("current", "events"):
            scope = engine._scope(name)
            (full, _objects), _ = packed(scope, rows, 4096, general=True)
            exact = full[0]["used_bytes"]
            legacy_scalar = [{"key": keys[0], "value": {"inline": {"present": 1}}}]
            for items, budget, fallback in ((rows, exact, False), (rows, exact - 1, True),
                                            (legacy_scalar, 4096, True)):
                with self.subTest(scope=name, budget=budget, fallback=fallback):
                    expected, _ = packed(scope, items, budget, general=True)
                    actual, grouped = packed(scope, items, budget, general=False)
                    self.assertEqual(actual, expected)
                    self.assertEqual(grouped, fallback)
                    self.assertEqual(len(actual[0]) > 1, budget == exact - 1)

    def test_cold_membership_lifetime_preserves_edges_and_rejects_corruption(self):
        engine = self._view()._engine
        rows = [{"key": ["π", n], "value": {"inline": {"present": n == 1}}} for n in (1, 2)]
        for name in ("current", "events"):
            scope = engine._scope(name)
            # Pages written by the historical general packer must satisfy the new reader.
            with engine.operation():
                root, = pages_module.PageTree._pack(engine, scope, "range-cell", rows)
                engine._commit(root)
            with engine.operation(), mock.patch.object(engine, "_node", wraps=engine._node) as node:
                self.assertEqual(engine._object_references(root["digest"], "range-cell"), ())
                node.assert_not_called()

        for field, invalid, error in (("first", ["π", True], "invalid components"),
                                      ("used_bytes", root["used_bytes"] - 1, "page bytes differ"),
                                      ("count", 3, "order/count differs")):
            with self.subTest(corrupt=field), engine.operation():
                body = self._body(root["digest"])
                body[field] = invalid
                corrupted = self._seal_fixture_node(body)
                with self.assertRaisesRegex(IndexIntegrityError, error):
                    engine._object_references(corrupted, "range-cell")

        with engine.operation():
            overflow = engine._encode({"note": "large historical membership " * 120})
            overflow_digest = overflow["overflow"]["digest"]
            repeated = [{"key": row["key"], "value": overflow} for row in rows]
            historical, = pages_module.PageTree._pack(engine, scope, "range-cell", repeated)
            engine._commit(historical)
        with engine.operation():
            self.assertEqual(engine._object_references(historical["digest"], "range-cell"),
                             (overflow_digest, overflow_digest))

        class MembershipWithLinks(pages_module.OccurrenceIndex):
            def _value_references(self, scope, key, value):
                return (overflow_digest,)

        linked = MembershipWithLinks(engine.packed)
        with linked.operation():
            generated, = linked._pack(scope, "range-cell", rows)
            self.assertEqual(linked._pending[generated["digest"]][2], (overflow_digest, overflow_digest))
        with linked.operation():
            self.assertEqual(linked._object_references(root["digest"], "range-cell"),
                             (overflow_digest, overflow_digest))

    def _physical_storage_codec_guards(self):
        from research_core.owner_content_storage import decode_page_bytes, encode_page_bytes

        arguments = dict(profile_sha256=PROFILE, integrity_error=IndexIntegrityError,
            table="storage_fixture", digest_column="digest", kind_column="kind",
            body_column="body", domain="storage-fixture")
        body = {"domain": "storage-fixture", "profile": PROFILE, "kind": "range-source",
                "value": {"qualification": "Straße: finite result only; " * 100}}
        raw = canonical_json_bytes(body)
        digest = hashlib.sha256(raw).hexdigest()
        packed = encode_page_bytes(raw, compressed=True)
        self.assertIsInstance(packed, bytes)
        self.assertLess(len(packed), len(raw))
        self.assertEqual(decode_page_bytes(packed), raw)
        self.assertEqual(decode_page_bytes(raw.decode("utf-8")), raw)
        self.assertEqual(encode_page_bytes(b"{}", compressed=True), "{}")
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("CREATE TABLE storage_fixture (digest TEXT PRIMARY KEY, kind TEXT, body TEXT)")
            legacy = pages_module.PageObjectStore(connection, **arguments)
            compressed = pages_module.PageObjectStore(connection, **arguments, compressed_storage=True)
            legacy._persist(digest, "range-source", raw)
            # An identical plaintext object remains shared rather than being
            # rewritten merely because the new writer can compress it.
            compressed._persist(digest, "range-source", raw)
            self.assertEqual(compressed.nodes_written, 0)
            self.assertEqual(compressed._load_record(digest, "range-source"), (body, len(raw)))
            self.assertEqual(connection.execute("SELECT typeof(body) FROM storage_fixture").fetchone()[0], "text")
            connection.execute("UPDATE storage_fixture SET body=?", (packed,))
            compressed._persist(digest, "range-source", raw)
            self.assertEqual(compressed.nodes_written, 0)
            self.assertEqual(compressed._load_record(digest, "range-source"), (body, len(raw)))
            with self.assertRaisesRegex(IndexIntegrityError, "invalid object storage"):
                legacy._load_record(digest, "range-source")
            # Authentication and cache accounting still use the uncompressed
            # canonical bytes, never the shorter storage frame.
            engine = pages_module.OccurrenceIndex(compressed)
            with engine.operation():
                self.assertEqual(engine._load(digest, "range-source"), body)
                self.assertGreaterEqual(engine._cache_bytes, len(raw))
            self.assertEqual(engine._cache_bytes, 0)
            header, stream = packed[:8], packed[16:]
            for malformed in (b"unknown", b"X" + packed[1:], packed[:-1], packed + b"tail",
                              header + (len(raw) - 1).to_bytes(8, "big") + stream,
                              header + (len(raw) + 1).to_bytes(8, "big") + stream,
                              header + bytes(8) + stream):
                connection.execute("UPDATE storage_fixture SET body=?", (malformed,))
                with self.assertRaisesRegex(IndexIntegrityError, "invalid object storage"):
                    compressed._load_record(digest, "range-source")
            noncanonical = json.dumps(body, ensure_ascii=False).encode("utf-8")
            connection.execute("UPDATE storage_fixture SET body=?",
                               (encode_page_bytes(noncanonical, compressed=True),))
            with self.assertRaisesRegex(IndexIntegrityError, "authentication failed"):
                compressed._load_record(digest, "range-source")
            connection.execute("DELETE FROM storage_fixture")
            with connection:
                plain_root = pages_module.OccurrenceIndex(legacy).empty_root(persist=True)
            rows = connection.execute("SELECT digest,kind,body FROM storage_fixture ORDER BY digest").fetchall()
            connection.execute("DELETE FROM storage_fixture")
            with connection:
                compressed_root = pages_module.OccurrenceIndex(compressed).empty_root(persist=True)
            self.assertEqual(plain_root, compressed_root)
            self.assertEqual([(d, k, decode_page_bytes(v)) for d, k, v in rows],
                             [(d, k, decode_page_bytes(v)) for d, k, v in connection.execute(
                                 "SELECT digest,kind,body FROM storage_fixture ORDER BY digest")])

    def _production_page_owner_guards(self):
        """The extracted owner receives schema/profile/error; it creates none."""
        arguments = dict(profile_sha256=PROFILE, integrity_error=IndexIntegrityError,
            table="production_page_fixture", digest_column="object_digest",
            kind_column="object_kind", body_column="object_json", domain="production-page-fixture")
        pure_store = pages_module.PageObjectStore(None, **arguments)
        pure = pages_module.OccurrenceIndex(pure_store)
        expected = pure.empty_root()
        self.assertEqual((pure_store.node_reads, pure_store.nodes_written), (0, 0))
        self.assertEqual((pure._cache, pure._pending, pure._depth), ({}, {}, 0))
        with pure.operation():
            value = {"payload": "x" * 8192}
            encoded = pure._encode(value)
            self.assertEqual(pure._decode(encoded), value)
            self.assertIsNotNone(pure._cached(("value", encoded["overflow"]["digest"],
                                              encoded["sha256"], encoded["size"])))
            forged = {**encoded, "overflow": {**encoded["overflow"],
                                               "count": encoded["overflow"]["count"] + 1}}
            with self.assertRaisesRegex(IndexIntegrityError, "summary"):
                pure._decode(forged)
        self.assertEqual((pure._cache, pure._pending, pure._depth), ({}, {}, 0))
        with self.assertRaisesRegex(IndexIntegrityError, "caller transaction"):
            pure.empty_root(persist=True)
        with closing(sqlite3.connect(":memory:")) as connection:
            store = pages_module.PageObjectStore(connection, **arguments)
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master").fetchall(), [])
            connection.execute("CREATE TABLE production_page_fixture "
                               "(object_digest TEXT PRIMARY KEY, object_kind TEXT, object_json TEXT)")
            engine = pages_module.OccurrenceIndex(store, cache_items_limit=1024,
                                                 cache_bytes_limit=8 * 1024 * 1024)
            connection.execute("BEGIN")
            self.assertEqual(engine.empty_root(persist=True), expected)
            rows = connection.execute("SELECT * FROM production_page_fixture ORDER BY object_digest").fetchall()
            self.assertEqual(store.nodes_written, len(rows))
            self.assertEqual(engine.build(()), expected)
            self.assertEqual(connection.execute("SELECT * FROM production_page_fixture ORDER BY object_digest").fetchall(), rows)
            self.assertEqual(store.nodes_written, len(rows))
            self.assertEqual(engine.audit_sources(expected, ()), 0)
            self.assertGreater(store.node_reads, 0)
            before = store.node_reads
            digest, kind, raw = rows[0]
            connection.execute("UPDATE production_page_fixture SET object_json=? WHERE object_digest=?",
                               ('{"duplicate":1,"duplicate":2}', digest))
            with self.assertRaisesRegex(IndexIntegrityError, "invalid object JSON"):
                store._load_record(digest, kind)
            self.assertEqual(store.node_reads, before + 1)
            # Use each altered encoding's own digest and a valid page envelope.
            # Rejection must preserve the distinction between malformed JSON
            # and a valid JSON value whose spelling is not the canonical one.
            template = canonical_json_bytes({**json.loads(raw), "probe": "placeholder"}).decode("utf-8")
            for literal, error in (
                (r'{"x":1,"\u0078":2}', "invalid object JSON"),
                ('{"x":1e999}', "invalid object JSON"),
                (r'"\u03bb"', "object authentication failed"),
                ("1E0", "object authentication failed"),
            ):
                with self.subTest(stored_literal=literal):
                    text = template.replace('"placeholder"', literal)
                    changed_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                    connection.execute("INSERT INTO production_page_fixture VALUES (?,?,?)",
                                       (changed_digest, kind, text))
                    with self.assertRaisesRegex(IndexIntegrityError, error):
                        store._load_record(changed_digest, kind)
            connection.rollback()
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM production_page_fixture").fetchone()[0], 0)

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

    def _source(self, owner_id, content, *, revision=1, origin=None,
                kind="evidence", variant="root", fields=None, document=None):
        from research_core.owner_content_access import SourceProjection
        variants = (variant,) if isinstance(variant, str) else variant
        values = {"content": content} if fields is None else fields
        projections = {name: {field: values.get(field, "")
                              for field in index_module.PROJECTION_FIELDS[name][kind]}
                       for name in variants}
        document = {} if document is None else document
        digest = hashlib.sha256(canonical_json_bytes({
            "identity": owner_id, "revision": revision, "fields": projections,
            "document": document,
        })).hexdigest()
        return SourceProjection(PROJECT, MISSION, kind, owner_id, revision,
                                digest, revision if origin is None else origin,
                                document, projections)

    def _publish(self, inventory):
        # Construct each supplied fixed snapshot in an empty bulk-import arena.
        # Install its immutable rows so one reader can still address both roots.
        with closing(sqlite3.connect(":memory:")) as snapshot:
            snapshot.execute("CREATE TABLE owner_content_index_node "
                             "(node_digest TEXT PRIMARY KEY, node_kind TEXT, node_json TEXT)")
            snapshot.execute("BEGIN")
            index = index_module.OwnerContentIndex(snapshot, PROFILE, integrity_error=IndexIntegrityError)
            descriptor = index.bootstrap(iter(inventory))
            rows = snapshot.execute("SELECT * FROM owner_content_index_node")
            self.connection.executemany("INSERT OR IGNORE INTO owner_content_index_node VALUES (?,?,?)", rows)
            self.connection.commit()
        return descriptor

    def _audit(self, descriptor, inventory):
        from research_core.owner_content_access import source_entries
        inventory = tuple(inventory)
        expected = {(directory, posting.key): posting.to_mapping()
                    for scope, source in inventory for directory, posting in source_entries(source, scope)}
        view = self._view(descriptor)
        self.assertEqual(view.audit_sources(iter(inventory)), len(expected))
        self.assertEqual({(directory, posting.key): posting.to_mapping()
                          for directory, posting in view.iter_entries()}, expected)

    def _keys(self, descriptor, query, **prefix_options):
        return tuple(item.key for item in self._view(descriptor).search_field(
            directory_prefix=self._prefix(**prefix_options), query=query,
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

    def test_positional_intersection_matches_literal_casefolded_substrings(self):
        bodies = {
            "evidence.contiguous": "abcde", "evidence.unordered": "abc--bcd--cde",
            "evidence.short-repeat": "aaa", "evidence.long-repeat": "aaaaa",
            "evidence.expanding-casefold": "Straße", "evidence.composed": "café",
            "evidence.decomposed": "cafe\u0301",
        }
        inventory = tuple(("retained_history", self._source(owner, body)) for owner, body in bodies.items())
        descriptor = self._publish(inventory)
        for query in ("abcde", "aaaa", "A", "aa", "SS", "STRASSE", "é", "e\u0301", "absent"):
            with self.subTest(query=query):
                expected = tuple(("evidence", owner, 1) for owner in sorted(bodies)
                                 if query.casefold() in bodies[owner].casefold())
                self.assertEqual(self._keys(descriptor, query), expected)
        directory = index_module.lexical_directory_key(
            PROJECT, MISSION, "retained_history", "root", "evidence", "content", "ss")
        folded = self._view(descriptor).posting(directory, ("evidence", "evidence.expanding-casefold", 1))
        self.assertEqual(folded.positions, (4,))
        self.assertEqual(folded.field_length, len("strasse"))
        self._audit(descriptor, inventory)

    def test_complete_graph_audit_can_be_compared_with_independent_field_rederivation(self):
        documents = {
            "evidence.first": {"title": "Wide", "content": "abaß"},
            "evidence.second": {"title": "", "content": "ba"},
        }
        inventory = tuple(("retained_history", self._source(owner, "", fields=fields))
                          for owner, fields in documents.items())
        descriptor = self._publish(inventory)
        expected = {}
        for owner, fields in documents.items():
            for field_name, original in fields.items():
                text = original.casefold()
                grams = {text[start:end] for start in range(len(text))
                         for end in range(start + 1, min(len(text), start + 3) + 1)}
                for gram in grams:
                    key = self._prefix(field=field_name) + (gram,)
                    positions = tuple(pos for pos in range(len(text)) if text.startswith(gram, pos))
                    expected[(key, ("evidence", owner, 1))] = (positions, len(text))
        audit = self._view(descriptor)
        observed = {(directory, posting.key): (posting.positions, posting.field_length)
                    for directory, posting in audit.iter_entries() if directory[0] == "lexical"}
        self.assertEqual(observed, expected)
        self.assertEqual(audit.audit_sources(iter(inventory)), len(expected) + len(documents))
        self.assertEqual(descriptor["contract_version"], 2)
        self.assertEqual(descriptor["root"]["count"], 5)  # Manifest roles, not logical postings.
        altered = replace(inventory[0][1], fields={"root": {
            **inventory[0][1].fields["root"], "content": "different qualified source"}})
        with self.assertRaises(IndexIntegrityError):
            audit.audit_sources(iter((("retained_history", altered), inventory[1])))

    def test_absent_directory_and_absent_posting_use_authenticated_paths(self):
        descriptor = self._publish((("retained_history", self._source("evidence.first", "needle")),))
        directory = self._prefix() + ("nee",)
        for action in (
            lambda view: tuple(view.search_field(directory_prefix=self._prefix(), query="zzz")),
            lambda view: view.posting(directory, ("evidence", "evidence.absent", 1)),
        ):
            with self.subTest(action=action):
                view = self._view(descriptor)
                self.assertFalse(action(view))
                self.assertGreater(view.node_reads, 0)
        self.connection.execute(
            "DELETE FROM owner_content_index_node WHERE node_digest = ?", (descriptor["root"]["digest"],))
        with self.assertRaisesRegex(IndexIntegrityError, "absent"):
            tuple(self._view(descriptor).search_field(directory_prefix=self._prefix(), query="zzz"))

    def _compact_relation_body(self, descriptor, name):
        view = self._view(descriptor)
        with view.operation():
            root = view._engine._roots(descriptor["root"])[name]
        return self._body(root["digest"])

    def _compact_reseal_page(self, body):
        """Rehash physical corruption with its byte extent, not stale-digest rejection."""
        field = "entries" if body["kind"] == "range-cell" else "children"
        body["used_bytes"] = len(canonical_json_bytes({
            "key_prefix": body["key_prefix"], field: body[field],
        }))
        return {"digest": self._seal_fixture_node(body), **{
            name: body[name] for name in ("kind", "count", "first", "last", "height", "used_bytes")
        }}

    def _compact_replace_relation(self, descriptor, name, summary):
        manifest = self._body(descriptor["root"]["digest"])
        self.assertEqual(manifest["kind"], "range-cell")
        selected = [row for row in manifest["entries"]
                    if tuple(manifest["key_prefix"] + row[0]) == (name,)]
        self.assertEqual(len(selected), 1)
        self.assertEqual(set(selected[0][1]), {"inline"})
        selected[0][1]["inline"] = summary
        return {**descriptor, "root": self._compact_reseal_page(manifest)}

    def _compact_replace_single_map(self, descriptor, map_body):
        occurrences = self._compact_relation_body(descriptor, "occurrences")
        self.assertEqual(occurrences["kind"], "range-cell")
        self.assertEqual(len(occurrences["entries"]), 1)
        binding = occurrences["entries"][0][1]["inline"]
        binding["map"] = self._compact_reseal_page(map_body)
        return self._compact_replace_relation(descriptor, "occurrences", self._compact_reseal_page(occurrences))

    def test_missing_posting_node_is_not_a_negative_search_result(self):
        descriptor = self._publish((("retained_history", self._source("evidence.first", "a")),))
        occurrence = self._compact_relation_body(descriptor, "occurrences")
        map_digest = occurrence["entries"][0][1]["inline"]["map"]["digest"]
        events = self._compact_relation_body(descriptor, "events")
        for digest, key in (
            (map_digest, ("evidence", "evidence.first", 1)),
            (index_module._hash(events), ("evidence", "missing", 1)),
        ):
            with self.subTest(missing=digest):
                self.connection.execute(
                    "DELETE FROM owner_content_index_node WHERE node_digest = ?", (digest,),
                )
                with self.assertRaisesRegex(IndexIntegrityError, "referenced object is absent"):
                    self._view(descriptor).posting(self._prefix() + ("a",), key)
                with self.assertRaisesRegex(IndexIntegrityError, "referenced object is absent"):
                    tuple(self._view(descriptor).search_field(directory_prefix=self._prefix(), query="a"))
                self.connection.rollback()

    def test_digest_mismatch_and_closed_descriptor_mismatch_reject(self):
        descriptor = self._publish((("retained_history", self._source("evidence.first", "a")),))
        for changes in (
            {"root": {**descriptor["root"], "count": descriptor["root"]["count"] + 1}},
            {"root": {**descriptor["root"], "used_bytes": descriptor["root"]["used_bytes"] + 1}},
            {"root": {**descriptor["root"], "extra": True}},
            {"projection_profile_digest": "f" * 64},
            {"contract_version": 1},
            {"contract_version": True},
            {"additional_field": "not authorized"},
        ):
            with self.subTest(changes=changes), self.assertRaises(IndexIntegrityError):
                self._view({**descriptor, **changes})

        digest = descriptor["root"]["digest"]
        body = self._body(digest)
        canonical = canonical_json_bytes(body).decode("utf-8")
        self.assertEqual(index_module._hash(body), digest)
        # The same decoded meaning and digest cannot authorize noncanonical
        # bytes; strict decoding also still rejects duplicate/nonfinite JSON.
        for encoded in (
            json.dumps(body, indent=2, ensure_ascii=True),
            canonical[:-1] + ',"count":5}',
            canonical.replace('"count":5', '"count":NaN', 1),
        ):
            with self.subTest(encoded=encoded):
                self.connection.execute(
                    "UPDATE owner_content_index_node SET node_json = ? WHERE node_digest = ?",
                    (encoded, digest),
                )
                with self.assertRaises(IndexIntegrityError):
                    self._view(descriptor)
        for changed in ({**body, "domain": "wrong"}, {**body, "scope": ["wrong"]}):
            self.connection.execute(
                "UPDATE owner_content_index_node SET node_json = ? WHERE node_digest = ?",
                (canonical_json_bytes(changed).decode("utf-8"), digest),
            )
            with self.assertRaisesRegex(IndexIntegrityError, "object authentication failed"):
                self._view(descriptor)
        body["count"] += 1
        self.connection.execute(
            "UPDATE owner_content_index_node SET node_json = ? WHERE node_digest = ?",
            (canonical_json_bytes(body).decode("utf-8"), digest),
        )
        with self.assertRaisesRegex(IndexIntegrityError, "object authentication failed"):
            self._view(descriptor)

    def test_rehashed_bad_positions_and_counts_are_rejected(self):
        descriptor = self._publish((("retained_history", self._source("evidence.first", "a")),))
        directory = self._prefix() + ("a",)
        posting = self._view(descriptor).posting(directory, ("evidence", "evidence.first", 1))
        self.assertIsNotNone(posting)
        occurrence = self._compact_relation_body(descriptor, "occurrences")
        map_digest = occurrence["entries"][0][1]["inline"]["map"]["digest"]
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
                        validate(posting.key, {**posting.to_mapping(), **changes}, directory)
        corruptions = (
            ("negative position", {"positions": [-1]}, None, IndexIntegrityError, "identity, origin or positions are invalid"),
            ("duplicate position", {"positions": [0, 0]}, None, IndexIntegrityError, "identity, origin or positions are invalid"),
            ("outside field", {"positions": [1]}, None, IndexIntegrityError, "positions exceed the casefolded field"),
            ("bool position", {"positions": [False]}, None, IndexIntegrityError, "identity, origin or positions are invalid"),
            ("unknown position shape", {"positions": [0], "extra": True}, None, IndexIntegrityError, "position vector payload differs"),
            ("false page count", None, {"count": 2}, IndexIntegrityError, "cell order/count differs"),
            ("false page height", None, {"height": 2}, IndexIntegrityError, "cell order/count differs"),
        )
        for name, payload, summary, error_type, message in corruptions:
            with self.subTest(corruption=name):
                body = self._body(map_digest)
                self.assertEqual(body["kind"], "range-cell")
                self.assertEqual(len(body["entries"]), 1)
                if payload is not None:
                    body["entries"][0][1] = {"inline": payload}
                if summary is not None:
                    body.update(summary)
                forged = self._compact_replace_single_map(descriptor, body)
                with self.assertRaisesRegex(error_type, message):
                    tuple(self._view(forged).search_field(directory_prefix=self._prefix(), query="a"))
                self.connection.rollback()

        occurrence = self._compact_relation_body(descriptor, "occurrences")
        occurrence["entries"][0][1]["inline"]["map"]["count"] += 1
        forged = self._compact_replace_relation(descriptor, "occurrences", self._compact_reseal_page(occurrence))
        with self.assertRaisesRegex(IndexIntegrityError, "scope/summary differs"):
            tuple(self._view(forged).search_field(directory_prefix=self._prefix(), query="a"))

    def test_rehashed_posting_order_and_child_summary_are_rejected(self):
        descriptor = self._publish(
            ("retained_history", self._source(f"evidence.{ordinal:03d}", "a")) for ordinal in range(32)
        )
        for corruption, message in (
            ("overlapping child keys", "branch range/count differs"),
            ("unordered occurrence keys", "cell order/count differs"),
            ("false child count", "scope/summary differs"),
        ):
            with self.subTest(corruption=corruption):
                body = self._compact_relation_body(descriptor, "occurrences")
                self.assertEqual(body["kind"], "range-branch")
                self.assertGreaterEqual(len(body["children"]), 2)
                # Compact child order is digest/kind/count/first/last/height/used_bytes.
                if corruption == "overlapping child keys":
                    body["children"][1][3] = list(body["children"][0][4])
                elif corruption == "unordered occurrence keys":
                    child = self._body(body["children"][0][0])
                    self.assertEqual(child["kind"], "range-cell")
                    self.assertGreaterEqual(len(child["entries"]), 4)
                    child["entries"][1], child["entries"][2] = child["entries"][2], child["entries"][1]
                    replacement = self._compact_reseal_page(child)
                    body["children"][0][0] = replacement["digest"]
                    body["children"][0][6] = replacement["used_bytes"]
                else:
                    body["children"][0][2] += 1
                    body["count"] += 1
                forged = self._compact_replace_relation(descriptor, "occurrences", self._compact_reseal_page(body))
                with self.assertRaisesRegex(IndexIntegrityError, message):
                    tuple(self._view(forged).postings(self._prefix() + ("a",)))
                self.connection.rollback()

    def test_paging_uses_numeric_revisions_and_the_frozen_descriptor(self):
        inventory = tuple(("retained_history", self._source("evidence.same", "needle", revision=revision))
                          for revision in (10, 1, 2))
        descriptor = self._publish(inventory)
        first, more = index_module.OwnerContentIndex.page(self._view(descriptor).search_field(
            directory_prefix=self._prefix(), query="needle"), 2)
        self.assertEqual(tuple(item.key[2] for item in first), (1, 2))
        self.assertTrue(more)
        successor = self._publish((*inventory, ("retained_history",
            self._source("evidence.same", "needle", revision=3, origin=11))))
        remaining, more = index_module.OwnerContentIndex.page(self._view(descriptor).search_field(
            directory_prefix=self._prefix(), query="needle", after=first[-1].key), 2)
        self.assertEqual(tuple(item.key[2] for item in remaining), (10,))
        self.assertFalse(more)
        current = tuple(self._view(successor).search_field(
            directory_prefix=self._prefix(), query="needle", after=first[-1].key))
        self.assertEqual(tuple(item.key[2] for item in current), (3, 10))
        old_cut = tuple(self._view(successor).search_field(
            directory_prefix=self._prefix(), query="needle", origin_commit_at_most=2))
        self.assertEqual(tuple(item.key[2] for item in old_cut), (1, 2))

    def test_descriptor_inventory_retains_owners_with_no_lexical_membership(self):
        inventory = tuple(("retained_history", self._source("evidence.empty", "", revision=revision))
                          for revision in (10, 1, 2))
        descriptor = self._publish(inventory)
        directory = index_module.inventory_directory_key(
            PROJECT, MISSION, "retained_history", "root", "evidence")
        page, more = index_module.OwnerContentIndex.page(self._view(descriptor).postings(directory), 2)
        self.assertEqual(tuple(posting.key[2] for posting in page), (1, 2))
        self.assertTrue(more)
        self.assertEqual(self._keys(descriptor, "empty"), ())
        self._audit(descriptor, inventory)
        with self.assertRaises(ValueError):
            tuple(self._view(descriptor).search_field(directory_prefix=self._prefix(), query=""))
        with self.assertRaisesRegex(ValueError, "^nonlexical postings cannot contain lexical positions$"):
            index_module._validate_posting_value(page[0].key,
                replace(page[0], positions=(0,)).to_mapping(), directory)

    def test_five_presence_predicates_preserve_bool_meaning_without_harvesting_prose(self):
        from research_core.owner_content_access import source_entries
        def source(kind, document, revision=1):
            return self._source(kind + ".first", "", revision=revision, kind=kind, document=document)
        def presence(value):
            return tuple((directory, posting) for directory, posting in source_entries(value, "current_at_cut")
                         if directory[0] == "current_field_presence")
        candidate = source("candidate", {
            "obligations": ["one"], "gaps": "legacy truthy field",
            "objections": {"legacy": False}, "circularity_risks": 1,
            "question": "not a fifth Candidate predicate",
        })
        context = source("context", {
            "known_omissions": ["one"],
            "treatments": {"unfinished": {"question": "not a checkpoint pointer"}},
            "gaps": ["not a Context predicate"],
        })
        self.assertEqual({(directory[3], directory[4]) for directory, _ in presence(candidate) + presence(context)}, {
            ("candidate", "obligations"), ("candidate", "gaps"), ("candidate", "objections"),
            ("candidate", "circularity_risks"), ("context", "known_omissions"),
        })
        for value in (None, False, 0, "", [], {}):
            with self.subTest(value=value):
                self.assertEqual(presence(source("candidate", {"gaps": value})), ())
                self.assertEqual(presence(source("context", {"known_omissions": value})), ())
        self.assertEqual(presence(source("context", {"treatments": {"unfinished": "open"}})), ())
        self.assertEqual(presence(source("branch", {"obligations": ["not applicable"]})), ())
        descriptor = self._publish((("current_at_cut", candidate), ("current_at_cut", context)))
        replacement = source("candidate", {"gaps": ["new"]}, 2)
        successor = self._publish((("current_at_cut", replacement), ("current_at_cut", context)))
        observed = tuple((directory, posting) for directory, posting in self._view(successor).iter_entries()
                         if directory[0] == "current_field_presence")
        self.assertEqual({directory[4] for directory, _ in observed}, {"gaps", "known_omissions"})
        self.assertEqual(sum(directory[0] == "current_field_presence"
                             for directory, _ in self._view(descriptor).iter_entries()), 5)
        self.assertEqual(self._keys(descriptor, "one", scope="current_at_cut", kind="candidate"), ())
        self._audit(successor, (("current_at_cut", replacement), ("current_at_cut", context)))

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
        capture = self._source("capture.first", "a", kind="capture", revision=0,
                               document={"executive_epoch_id": None, "capture_kind": "output"})
        capture = replace(capture, inventory_metadata={"capture_descriptor": {
            "id": capture.handle, "origin_epoch_id": None, "capture_kind": "output",
            "qualifications": metadata["qualifications"],
        }})
        descriptor = self._publish((("current_at_cut", capture),))
        metadata["qualifications"][0]["scope"].append("caller-side mutation")
        for digest, (_kind, encoded) in self._rows().items():
            body = json.loads(encoded)
            self.assertEqual(encoded.encode("utf-8"), canonical_json_bytes(body))
            self.assertEqual(digest, index_module._hash(body))
        directory = index_module.inventory_directory_key(PROJECT, MISSION, "current_at_cut", "root", "capture")
        key = ("capture", "capture.first", 0)
        view = self._view(descriptor)
        returned = view.posting(directory, key)
        expected = [{"scope": ["fixed order", "π", -0.0, 1e-7]}]
        self.assertEqual(returned.metadata["capture_descriptor"]["qualifications"], expected)
        returned.metadata["capture_descriptor"]["qualifications"][0]["scope"].append("result-side mutation")
        self.assertEqual(view.posting(directory, key).metadata["capture_descriptor"]["qualifications"], expected)
        self.assertEqual(self._view(descriptor).posting(directory, key).metadata["capture_descriptor"]["qualifications"], expected)
        lexical_directory = self._prefix(scope="current_at_cut", kind="capture") + ("a",)
        lexical = view.posting(lexical_directory, key)
        lexical.metadata["reference"]["identity"] = "caller-mutated"
        self.assertEqual(view.posting(lexical_directory, key).metadata["reference"]["identity"], "capture.first")
        self._audit(descriptor, (("current_at_cut", capture),))

    def test_rare_and_absent_query_node_reads_do_not_scan_growing_posting_populations(self):
        descriptor = None
        observations = {"needle": [], "zzq": []}
        routed_observations = {query: [] for query in observations}
        measurements = []
        manifest_scope = pages_module.OccurrenceIndex._ROOT
        event_scope = manifest_scope + ("events",)
        occurrence_scope = manifest_scope + ("occurrences",)
        rare_map_scope = ("occurrence-field-map", PROJECT, MISSION, "root", "evidence", "evidence.rare")
        original_node = pages_module.PageTree._node

        def read_query(query, *, scan_events=False):
            statements, routed = [], {}

            def counted_node(tree, root, scope, *, children=True):
                # A routed visit authenticates its immediate children too.
                # Those children=False calls are bounded page fanout, not
                # additional descents into their unrelated subtrees.
                if children:
                    routed[scope] = routed.get(scope, 0) + 1
                return original_node(tree, root, scope, children=children)

            self.connection.set_trace_callback(statements.append)
            try:
                with mock.patch.object(pages_module.PageTree, "_node", counted_node):
                    view = self._view(descriptor)
                    if scan_events:
                        # Discriminator: real authenticated population reads,
                        # not fabricated counters or changed query results.
                        with view.operation():
                            engine = view._engine
                            roots = engine._roots(descriptor["root"])
                            for _entry in engine._items(roots["events"], event_scope):
                                pass
                    page, more = view.page(view.search_field(directory_prefix=self._prefix(), query=query), 2)
            finally:
                self.connection.set_trace_callback(None)
            self.assertEqual(tuple(posting.key[1] for posting in page),
                             ("evidence.rare",) if query == "needle" else ())
            self.assertFalse(more)
            reads = [statement for statement in statements if statement.startswith("SELECT")]
            self.assertTrue(reads)
            self.assertTrue(all("WHEREnode_digest=" in statement.replace(" ", "") for statement in reads))
            self.assertEqual(len(reads), view.node_reads)
            return view.node_reads, routed

        def assert_routed_work(query, routed, geometry):
            # This fixture has one retained revision per owner and no ordinary
            # owner contains any needle trigram. Each initial rare gram takes
            # three event routes and two occurrence routes. Resolving its one
            # result adds one occurrence route; exhaustion adds two of each.
            # An absent gram takes only floor/lower event routes. A route visits
            # at most height+1 nodes, independently of posting population.
            grams = len({query[offset:offset + 3] for offset in range(len(query) - 2)})
            event_routes = 3 * grams + 2 if query == "needle" else 2
            occurrence_routes = 2 * grams + 3 if query == "needle" else 0
            self.assertLessEqual(routed.get(event_scope, 0),
                                 event_routes * (geometry["event_height"] + 1), "events routed work")
            self.assertLessEqual(routed.get(occurrence_scope, 0),
                                 occurrence_routes * (geometry["occurrence_height"] + 1), "occurrences routed work")
            allowed = {manifest_scope, event_scope, occurrence_scope}
            if query == "needle":
                # The six-character rare source has one leaf-sized field map:
                # one binding authentication and one exact lookup per gram.
                self.assertLessEqual(routed.get(rare_map_scope, 0), grams + 1, "rare map routed work")
                allowed.add(rare_map_scope)
            self.assertFalse(set(routed) - allowed, "query visited an unrelated relation or owner map")

        for size in (96, 384):
            additions = [("retained_history", self._source(f"evidence.ordinary.{ordinal:04}", "ordinary"))
                         for ordinal in range(size)]
            additions.append(("retained_history", self._source("evidence.rare", "needle")))
            descriptor = self._publish(additions)
            for query in observations:
                count, routed = read_query(query)
                observations[query].append(count)
                routed_observations[query].append(routed)
            # Inspect only the two relation roots outside the measured query
            # intervals. Their height/fanout distinguishes compact-page shape
            # changes without traversing the unrelated posting population.
            events = self._compact_relation_body(descriptor, "events")
            occurrences = self._compact_relation_body(descriptor, "occurrences")
            measurements.append({
                "population": size,
                "needle_node_reads": observations["needle"][-1],
                "zzq_node_reads": observations["zzq"][-1],
                "event_height": events["height"],
                "event_root_children": len(events.get("children", ())),
                "occurrence_height": occurrences["height"],
                "occurrence_root_children": len(occurrences.get("children", ())),
            })
        # These fixed numeric observations survive a subsequent scaling
        # assertion failure; they neither relax the caps nor pass the test.
        print("MR_COMPACT_QUERY_READS=" + json.dumps({
            "measurements": measurements,
            "limits": ["Two synthetic populations; keyed query reads, not retained-corpus performance."],
        }, sort_keys=True))
        for query, counts in observations.items():
            with self.subTest(query=query, node_reads=counts):
                self.assertLess(max(counts), 96)
                for routed, geometry in zip(routed_observations[query], measurements):
                    assert_routed_work(query, routed, geometry)
        # Correct empty results and digest-keyed SQL alone would admit a scan.
        # The structural oracle must reject one on the larger real fixture,
        # independently of the unchanged absolute node-read cap above.
        _scan_reads, scanned = read_query("zzq", scan_events=True)
        with self.assertRaisesRegex(AssertionError, "events routed work"):
            assert_routed_work("zzq", scanned, measurements[-1])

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

    def test_bulk_bootstrap_requires_empty_transaction_and_preserves_rollback_and_collisions(self):
        self.connection.execute("BEGIN")
        empty = self._view().bootstrap(iter(()))
        self.assertEqual(empty, index_module.empty_descriptor(PROFILE))
        self.assertTrue(self.connection.in_transaction)
        self._audit(empty, ())
        self.connection.rollback()
        self.assertEqual(self._rows(), {})
        inventory = (("retained_history", self._source("evidence.new", "different bootstrap graph", revision=2)),)
        with self.assertRaisesRegex(IndexIntegrityError, "writer transaction"):
            self._view().bootstrap(iter(inventory))
        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(self._rows(), {})
        self.connection.execute("BEGIN")
        uncommitted = self._view().bootstrap(iter(inventory))
        self.assertTrue(self.connection.in_transaction)
        self.assertEqual(self._keys(uncommitted, "bootstrap"), (("evidence", "evidence.new", 2),))
        self.connection.rollback()
        self.assertEqual(self._rows(), {})
        with self.assertRaisesRegex(IndexIntegrityError, "absent"):
            self._view(uncommitted)
        # Inject actual different bytes at one content address only after the
        # empty-storage admission. Ordinary collision detection and caller
        # rollback must discard both this row and any preceding child writes.
        self.connection.execute("BEGIN")
        collision = self._view()
        persist = collision._engine.packed._persist
        injected = []
        def collide(digest, kind, raw):
            if not injected:
                self.connection.execute("INSERT INTO owner_content_index_node VALUES (?, ?, ?)",
                                        (digest, kind, "{}"))
                injected.append(digest)
            return persist(digest, kind, raw)
        with mock.patch.object(collision._engine.packed, "_persist", side_effect=collide):
            with self.assertRaisesRegex(IndexIntegrityError, "persisted object collision"):
                collision.bootstrap(iter(inventory))
        self.assertTrue(injected)
        self.assertTrue(self.connection.in_transaction)
        self.connection.rollback()
        self.assertEqual(self._rows(), {})
        old = self._publish((("retained_history", self._source("evidence.old", "retained")),))
        committed = self._rows()
        self.connection.execute("BEGIN")
        for view in (self._view(), self._view(old)):
            with self.assertRaises(IndexIntegrityError):
                view.bootstrap(iter(inventory))
            self.assertEqual(self._rows(), committed)
        self.connection.rollback()
        self.assertEqual(self._keys(old, "retained"), (("evidence", "evidence.old", 1),))


if __name__ == "__main__":
    unittest.main()
