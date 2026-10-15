"""Loaded graph-reader residency guards; run only on admitted RH staging.

RH_NATIVE_INDEX_LIBRARY / RH_NATIVE_INDEX_SHA256 identify the candidate reader.
The two-DSO gate additionally requires RH_NATIVE_INDEX_ORIGINAL_LIBRARY and
RH_NATIVE_INDEX_ORIGINAL_SHA256, naming the separately retained original reader.
Both artifacts use NativeConnection's real sealed-file/hash admission. Each load
order runs in a fresh process; changing environment variables in an already
loaded process would not establish dynamic-linker load-order isolation.

The fixture reuses the real, small temporal import/timeline inputs. It is not a
retained full-corpus build, scientific-source qualification, or latency bound.
Only disposable fixture copies are deliberately corrupted or made writable.
"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for _path in (PACKAGE_ROOT, TEST_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from research_core.native_store import NativeConnection, _source
from test_owner_content_temporal_integration import _fixture


COUNTERS = (
    "graph_temporal_object_validations", "graph_temporal_object_reuses",
    "graph_page_loads", "graph_owner_cache_hits", "graph_owner_cache_misses",
    "graph_owner_cache_bytes", "graph_owner_cache_entries",
    "graph_temporal_resident_objects",
)
_CANDIDATE_ENV = ("RH_NATIVE_INDEX_LIBRARY", "RH_NATIVE_INDEX_SHA256")
_ORIGINAL_ENV = ("RH_NATIVE_INDEX_ORIGINAL_LIBRARY", "RH_NATIVE_INDEX_ORIGINAL_SHA256")
_NATIVE_READY = os.name == "posix" and all(os.environ.get(key) for key in _CANDIDATE_ENV)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _identity(path):
    value = path.stat()
    return (value.st_dev, value.st_ino, value.st_mode, value.st_nlink,
            value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _open(path, *, library="candidate", immutable=True, readonly=True, transaction=True):
    uri = path.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rw")
    if immutable:
        uri += "&immutable=1"
    connection = sqlite3.connect(uri, uri=True, isolation_level=None)
    try:
        selected = _ORIGINAL_ENV if library == "original" else _CANDIDATE_ENV
        # Select an explicitly supplied artifact, never replace a function on an
        # already loaded connection or weaken the native admission check.
        environment = dict(zip(_CANDIDATE_ENV, (os.environ[key] for key in selected)))
        with patch.dict(os.environ, environment):
            bridge = NativeConnection(connection)
        if transaction:
            connection.execute("BEGIN")
        return connection, bridge
    except BaseException:
        connection.close()
        raise


def _probe(bridge, descriptor, page_id, *, cursor=0, limit=128, **changes):
    request = {"op": "audit_graph_node", "kind": "temporal_page", "id": page_id,
               "cursor": cursor, "limit": limit, "byte_limit": 1024 * 1024}
    request.update(changes)
    return bridge.call("rhx_read", descriptor, request)


def _stream(bridge, descriptor, page_id, *, limit=128):
    responses, cursor = [], 0
    for _ in range(1024):  # Tiny fixture, bounded independently of native done.
        response = _probe(bridge, descriptor, page_id, cursor=cursor, limit=limit)
        if (response.get("contract") != "rhx.graph-probe.v1" or response["cursor"] != cursor
                or response["complete_graph"] is not False
                or response["source_relation"] is not False or not response["node"]["authenticated"]):
            raise AssertionError("graph response changed its proof/continuation scope")
        if responses and any(response[name] != responses[0][name] for name in ("node", "total_rows")):
            raise AssertionError("graph object summary changed during pagination")
        end = cursor + len(response["rows"])
        if len(response["rows"]) > limit or response["done"] != (end == response["total_rows"]):
            raise AssertionError("graph rows disagree with bounded object extent")
        responses.append(response)
        if response["done"]:
            if response["next_cursor"] is not None:
                raise AssertionError("terminal graph response retained a continuation")
            if sum(len(item["rows"]) for item in responses) != response["total_rows"]:
                raise AssertionError("graph stream did not cover its complete object")
            return responses
        following = response["next_cursor"]
        if type(following) is not int or following <= cursor or following != end:
            raise AssertionError("graph response made no cursor progress")
        cursor = following
    raise AssertionError("small graph fixture exceeded its response bound")


def _stats(bridge):
    return bridge.call("rhx_stats")["counters"]


def _import_fixture(path):
    retained, current, events, _ = _fixture()
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        bridge = NativeConnection(connection)
        connection.execute("BEGIN IMMEDIATE")

        def send(request):
            return json.loads(connection.execute("SELECT rhx_import(?)", (_json(request),)).fetchone()[0])

        send({"action": "begin", "temporal": {"project_id": "project", "source_cut": 8, "target_cut": 9}})
        for source in retained:
            send({"action": "append", "retained": [_source(source)], "current": []})
        send({"action": "append", "retained": [], "current": [_source(source) for source in current]})
        for start in range(0, len(events), 2):
            send({"action": "temporal_events", "events": events[start:start + 2]})
        descriptor = send({"action": "temporal_finish"})
        bridge.call("rhx_finalize", None, descriptor)
        connection.execute("COMMIT")
        connection.execute("PRAGMA journal_mode=DELETE")
        # These are fixture selectors only. Every tested response authenticates
        # its selected ID through the manifest's real temporal directory.
        pages = [(int(row[0]), bytes(row[1])) for row in connection.execute(
            "SELECT id,body FROM rhx_index_pages WHERE substr(body,1,8)=? ORDER BY id", (b"RHXTMV02",))]
        if not pages or len(pages) > 128:
            raise AssertionError("tiny temporal fixture page envelope changed")
        leaves = [(page_id, raw) for page_id, raw in pages if raw[17] == 0]
        page_id, raw = max(leaves, key=lambda pair: int.from_bytes(pair[1][68:72], "little"))
        if int.from_bytes(raw[68:72], "little") < 2:
            raise AssertionError("fixture cannot exercise unseen body rows")
    path.chmod(0o400)
    return descriptor, page_id, tuple(page_id for page_id, _ in pages)


def _write_denied(connection):
    try:
        connection.execute("CREATE TABLE main.forbidden_graph_cache_write(value INTEGER)")
    except sqlite3.DatabaseError as error:
        if getattr(error, "sqlite_errorcode", 0) & 0xFF != sqlite3.SQLITE_READONLY:
            raise
    else:
        raise AssertionError("immutable read connection accepted a durable write")


def _two_dso_worker(path, descriptor, page_id, order, survivor):
    """Fresh child process: no extension was loaded before this function."""
    before_database = _identity(path)
    artifacts = {name: Path(os.environ[variables[0]])
                 for name, variables in (("candidate", _CANDIDATE_ENV), ("original", _ORIGINAL_ENV))}
    if artifacts["candidate"].resolve() == artifacts["original"].resolve():
        raise AssertionError("two-DSO qualification requires distinct library files")
    before_libraries = {name: (_identity(file), hashlib.sha256(file.read_bytes()).hexdigest())
                        for name, file in artifacts.items()}
    if before_libraries["candidate"][1] == before_libraries["original"][1]:
        raise AssertionError("two-DSO qualification requires distinct reader artifacts")
    readers = {}
    try:
        for name in order.split(","):
            readers[name] = _open(path, library=name)
        first = {name: _probe(bridge, descriptor, page_id, limit=1)
                 for name, (_, bridge) in readers.items()}
        if first["candidate"] != first["original"] or first["candidate"]["done"]:
            raise AssertionError("loaded readers disagree or fixture did not paginate")
        cursor = first["candidate"]["next_cursor"]
        second = {name: _probe(bridge, descriptor, page_id, cursor=cursor, limit=1)
                  for name, (_, bridge) in readers.items()}
        if second["candidate"] != second["original"]:
            raise AssertionError("loaded readers disagree after temporal continuation")
        candidate = _stats(readers["candidate"][1])
        original = _stats(readers["original"][1])
        missing = [name for name in COUNTERS if name not in candidate]
        unexpected = [name for name in COUNTERS if name in original]
        if missing or unexpected:
            raise AssertionError(
                f"DSO implementation isolation failed: order={order}, survivor={survivor}, "
                f"candidate_missing={missing}, original_unexpected={unexpected}"
            )
        if candidate["graph_temporal_object_validations"] != 1 or candidate["graph_temporal_object_reuses"] < 1:
            raise AssertionError("candidate did not reuse its own authenticated object")
        for connection, _ in readers.values():
            _write_denied(connection)
        expected = _stream(readers["original"][1], descriptor, page_id)
        if _stream(readers["candidate"][1], descriptor, page_id) != expected:
            raise AssertionError("loaded readers disagree on complete temporal object")
        peer = "original" if survivor == "candidate" else "candidate"
        readers.pop(peer)[0].close()
        if _stream(readers[survivor][1], descriptor, page_id) != expected:
            raise AssertionError("closing peer library broke the surviving connection")
        surviving_stats = _stats(readers[survivor][1])
        if (survivor == "candidate") != all(name in surviving_stats for name in COUNTERS):
            raise AssertionError("surviving connection changed its implementation")
        _write_denied(readers[survivor][0])
    finally:
        for connection, _ in readers.values():
            connection.close()
    if _identity(path) != before_database:
        raise AssertionError("two-reader exercise altered the sealed fixture")
    for name, file in artifacts.items():
        if (_identity(file), hashlib.sha256(file.read_bytes()).hexdigest()) != before_libraries[name]:
            raise AssertionError("two-reader exercise altered a library artifact")
    return {"order": order, "survivor": survivor, "outputs_equal": True,
            "writes_denied": True, "original_unchanged": True}


@unittest.skipUnless(_NATIVE_READY, "requires POSIX and the exact staging-admitted candidate native library")
class RetainedGraphAuditCacheNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_directory = tempfile.TemporaryDirectory(prefix="rhx-graph-cache-fixture-")
        cls.addClassCleanup(cls.fixture_directory.cleanup)
        cls.fixture_path = Path(cls.fixture_directory.name) / "sealed.sqlite3"
        cls.descriptor, cls.page_id, cls.page_ids = _import_fixture(cls.fixture_path)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rhx-graph-cache-case-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "fixture.sqlite3"
        shutil.copyfile(self.fixture_path, self.path)
        self.path.chmod(0o400)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o400)
        self.assertEqual(self.path.stat().st_nlink, 1)
        self.assertFalse(any(Path(str(self.path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")))

    def open(self, **kwargs):
        connection, bridge = _open(self.path, **kwargs)
        self.addCleanup(connection.close)
        return connection, bridge

    def assert_candidate_stats(self, bridge):
        counters = _stats(bridge)
        for name in COUNTERS:
            self.assertIs(type(counters[name]), int, name)
            self.assertGreaterEqual(counters[name], 0, name)
        self.assertLessEqual(counters["graph_owner_cache_entries"], 2048)
        self.assertLessEqual(counters["graph_owner_cache_bytes"], 8 * 1024 * 1024)
        self.assertLessEqual(counters["graph_temporal_resident_objects"], 1)
        return counters

    def test_protected_immutable_transaction_reuses_page_and_cold_reopen_matches(self):
        before = _identity(self.path)
        connection, bridge = self.open()
        self.assertTrue(connection.in_transaction)
        baseline = self.assert_candidate_stats(bridge)
        first = _probe(bridge, self.descriptor, self.page_id, limit=1)
        self.assertFalse(first["done"])
        warm = self.assert_candidate_stats(bridge)
        self.assertEqual(warm["graph_temporal_object_validations"] - baseline["graph_temporal_object_validations"], 1)
        self.assertEqual(warm["graph_temporal_resident_objects"], 1)
        self.assertGreater(warm["graph_page_loads"], baseline["graph_page_loads"])
        self.assertGreater(warm["graph_owner_cache_misses"], 0)
        second = _probe(bridge, self.descriptor, self.page_id, cursor=first["next_cursor"], limit=1)
        continued = self.assert_candidate_stats(bridge)
        self.assertEqual(continued["graph_temporal_object_validations"], warm["graph_temporal_object_validations"])
        self.assertEqual(continued["graph_temporal_object_reuses"] - warm["graph_temporal_object_reuses"], 1)
        self.assertGreater(continued["graph_owner_cache_hits"], warm["graph_owner_cache_hits"])
        expected = _stream(bridge, self.descriptor, self.page_id)
        self.assertEqual(_stream(bridge, self.descriptor, self.page_id), expected)
        _write_denied(connection)
        connection.close()

        reopened, cold = self.open()
        self.assertEqual(self.assert_candidate_stats(cold)["graph_temporal_object_validations"], 0)
        self.assertEqual(_probe(cold, self.descriptor, self.page_id, limit=1), first)
        self.assertEqual(_probe(cold, self.descriptor, self.page_id, cursor=first["next_cursor"], limit=1), second)
        self.assertEqual(_stream(cold, self.descriptor, self.page_id), expected)
        self.assertEqual(self.assert_candidate_stats(cold)["graph_temporal_object_validations"], 1)
        self.assertTrue(reopened.in_transaction)
        self.assertEqual(_identity(self.path), before)

    def test_only_one_temporal_object_is_resident(self):
        _, bridge = self.open()
        self.assertGreater(len(self.page_ids), 1)
        other = next(page for page in self.page_ids if page != self.page_id)
        first = _probe(bridge, self.descriptor, self.page_id, limit=1)
        _probe(bridge, self.descriptor, other, limit=1)
        self.assertEqual(_probe(bridge, self.descriptor, self.page_id, limit=1), first)
        counters = self.assert_candidate_stats(bridge)
        self.assertEqual(counters["graph_temporal_object_validations"], 3)
        self.assertEqual(counters["graph_temporal_object_reuses"], 0)
        self.assertEqual(counters["graph_temporal_resident_objects"], 1)

    def test_unprotected_or_nonimmutable_or_autocommit_callers_do_not_reuse(self):
        cases = (
            {"immutable": False, "readonly": False, "transaction": True, "mode": 0o600},
            {"immutable": False, "readonly": True, "transaction": True, "mode": 0o400},
            {"immutable": True, "readonly": True, "transaction": False, "mode": 0o400},
            {"immutable": True, "readonly": True, "transaction": True, "mode": 0o600},
        )
        for case in cases:
            with self.subTest(case=case):
                self.path.chmod(case["mode"])
                connection, bridge = self.open(**{key: value for key, value in case.items() if key != "mode"})
                first = _probe(bridge, self.descriptor, self.page_id, limit=1)
                self.assertEqual(_probe(bridge, self.descriptor, self.page_id, limit=1), first)
                counters = self.assert_candidate_stats(bridge)
                self.assertEqual(counters["graph_temporal_object_validations"], 2)
                self.assertEqual(counters["graph_temporal_object_reuses"], 0)
                self.assertEqual(counters["graph_temporal_resident_objects"], 0)
                connection.close()

    def test_same_file_metadata_change_poisoned_until_cold_reopen(self):
        connection, bridge = self.open()
        expected = _probe(bridge, self.descriptor, self.page_id, limit=1)
        before = self.path.stat()
        os.utime(self.path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        self.assertEqual(self.path.stat().st_ino, before.st_ino)
        for _ in range(2):
            with self.assertRaisesRegex(sqlite3.DatabaseError, "graph immutable source changed"):
                _probe(bridge, self.descriptor, self.page_id, limit=1)
            counters = self.assert_candidate_stats(bridge)
            self.assertEqual(counters["graph_temporal_resident_objects"], 0)
            self.assertEqual(counters["graph_owner_cache_entries"], 0)
            self.assertEqual(counters["graph_owner_cache_bytes"], 0)
        connection.close()
        _, reopened = self.open()
        self.assertEqual(_probe(reopened, self.descriptor, self.page_id, limit=1), expected)
        self.assertEqual(self.assert_candidate_stats(reopened)["graph_temporal_object_validations"], 1)

    def test_unavailable_source_metadata_poisons_reader_even_after_same_file_returns(self):
        connection, bridge = self.open()
        expected = _probe(bridge, self.descriptor, self.page_id, limit=1)
        before = self.path.stat()
        held_path = self.path.with_suffix(".held.sqlite3")
        self.assertFalse(held_path.exists())
        # This is the exact disposable fixture, not a retained result. Keep the
        # inode open but temporarily remove the path needed for source evidence.
        self.path.rename(held_path)
        try:
            with self.assertRaisesRegex(sqlite3.DatabaseError, "graph immutable source metadata is unavailable"):
                _probe(bridge, self.descriptor, self.page_id, limit=1)
            self.assertEqual(self.assert_candidate_stats(bridge)["graph_temporal_resident_objects"], 0)
        finally:
            held_path.rename(self.path)
        self.assertEqual(self.path.stat().st_ino, before.st_ino)
        with self.assertRaisesRegex(sqlite3.DatabaseError, "reopen the reader"):
            _probe(bridge, self.descriptor, self.page_id, limit=1)
        self.assertEqual(self.assert_candidate_stats(bridge)["graph_owner_cache_entries"], 0)
        connection.close()
        _, reopened = self.open()
        self.assertEqual(_probe(reopened, self.descriptor, self.page_id, limit=1), expected)
        self.assertEqual(self.assert_candidate_stats(reopened)["graph_temporal_object_validations"], 1)

    def test_failed_requests_clear_residency_but_valid_cold_read_recovers(self):
        _, bridge = self.open()
        expected = _probe(bridge, self.descriptor, self.page_id, limit=1)
        bad_requests = ({"limit": 129}, {"cursor": 2**32}, {"byte_limit": 1}, {"id": 0})
        for changed in bad_requests:
            with self.subTest(changed=changed):
                previous = self.assert_candidate_stats(bridge)["graph_temporal_object_validations"]
                with self.assertRaises(sqlite3.DatabaseError):
                    _probe(bridge, self.descriptor, self.page_id, **changed)
                cleared = self.assert_candidate_stats(bridge)
                self.assertEqual(cleared["graph_temporal_resident_objects"], 0)
                self.assertEqual(cleared["graph_owner_cache_entries"], 0)
                self.assertEqual(_probe(bridge, self.descriptor, self.page_id, limit=1), expected)
                self.assertGreater(self.assert_candidate_stats(bridge)["graph_temporal_object_validations"], previous)
        with self.assertRaises(sqlite3.DatabaseError):
            _probe(bridge, {**self.descriptor, "root_digest": "0" * 64}, self.page_id, limit=1)
        self.assertEqual(self.assert_candidate_stats(bridge)["graph_temporal_resident_objects"], 0)
        self.assertEqual(_probe(bridge, self.descriptor, self.page_id, limit=1), expected)

    def test_reauthenticated_missing_dictionaries_reject_even_epoch_only_cursor(self):
        self.path.chmod(0o600)
        connection, bridge = self.open(immutable=False, readonly=False)
        expected = _probe(bridge, self.descriptor, self.page_id)
        raw = connection.execute("SELECT manifest FROM rhx_index_meta WHERE singleton=1").fetchone()[0]
        manifest = json.loads(raw)
        self.assertEqual(_json(manifest).encode(), raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), self.descriptor["root_digest"])
        # The final output row is an epoch; it needs no emitted owner/term value.
        # Missing dictionaries must still fail the full node check before slice.
        cursor = expected["total_rows"] - 1
        for name, message in (("owner_keys", "compact owner identity absent"),
                              ("terms_by_id", "compact term identity absent")):
            with self.subTest(dictionary=name):
                damaged = deepcopy(manifest)
                owner = damaged["temporal"] if name == "owner_keys" else damaged["temporal"]["compact"]
                self.assertIsNotNone(owner[name])
                owner[name] = None
                encoded = _json(damaged).encode()
                changed = {**self.descriptor, "root_digest": hashlib.sha256(encoded).hexdigest()}
                connection.execute("SAVEPOINT corrupt_dictionary")
                try:
                    connection.execute("UPDATE rhx_index_meta SET manifest=? WHERE singleton=1", (encoded,))
                    # The specific dictionary error distinguishes full node
                    # validation from a stale manifest/descriptor rejection.
                    with self.assertRaisesRegex(sqlite3.DatabaseError, message):
                        _probe(bridge, changed, self.page_id, cursor=cursor, limit=1)
                    self.assertEqual(self.assert_candidate_stats(bridge)["graph_temporal_resident_objects"], 0)
                finally:
                    connection.execute("ROLLBACK TO corrupt_dictionary")
                    connection.execute("RELEASE corrupt_dictionary")
                self.assertEqual(_probe(bridge, self.descriptor, self.page_id), expected)

    def test_authenticated_unreturned_leaf_corruption_cannot_be_cached_as_valid(self):
        for kind, message in (("duplicate", "leaf versions overlap or are unordered"),
                              ("zero-term", "compact term zero is invalid")):
            with self.subTest(kind=kind):
                damaged_path = self.path.parent / (kind + ".sqlite3")
                shutil.copyfile(self.fixture_path, damaged_path)
                with closing(sqlite3.connect(damaged_path, isolation_level=None)) as writer:
                    original_manifest = writer.execute(
                        "SELECT manifest FROM rhx_index_meta WHERE singleton=1").fetchone()[0]
                    manifest = json.loads(original_manifest)
                    self.assertEqual(_json(manifest).encode(), original_manifest)
                    directory_root = manifest["temporal"]["tree"]["directory"]
                    self.assertEqual(directory_root["height"], 0, "fixture forging is restricted to one directory leaf")
                    directory = writer.execute("SELECT body FROM rhx_index_pages WHERE id=?",
                                               (directory_root["id"],)).fetchone()[0]
                    self.assertEqual(directory[:8], b"RHXMAP02")
                    self.assertEqual(directory[16:18], b"\0\0")
                    original = writer.execute("SELECT body FROM rhx_index_pages WHERE id=?",
                                              (self.page_id,)).fetchone()[0]
                    self.assertEqual(original[:8], b"RHXTMV02")
                    self.assertEqual(original[17], 0)
                    count = int.from_bytes(original[68:72], "little")
                    self.assertGreaterEqual(count, 2)
                    self.assertEqual(len(original), 72 + 40 * count)
                    changed = bytearray(original)
                    last = 72 + 40 * (count - 1)
                    if kind == "duplicate":
                        changed[last:last + 40] = original[last - 40:last]
                    else:
                        changed[last:last + 8] = bytes(8)
                    changed = bytes(changed)
                    domain = b"rhx.temporal-stable-page-directory.v1\0" + self.page_id.to_bytes(8, "big")
                    old_digest = hashlib.sha256(domain + original).digest()
                    new_digest = hashlib.sha256(domain + changed).digest()
                    prefix = (8).to_bytes(4, "little") + self.page_id.to_bytes(8, "big") + (32).to_bytes(4, "little")
                    old_entry, new_entry = prefix + old_digest, prefix + new_digest
                    self.assertEqual(directory.count(old_entry), 1)
                    changed_directory = directory.replace(old_entry, new_entry, 1)
                    self.assertEqual(len(changed_directory), len(directory))
                    directory_root["digest"] = list(hashlib.sha256(
                        b"rhx.mutable-ordered-page.v2\0" + changed_directory).digest())
                    encoded = _json(manifest).encode()
                    descriptor = {**self.descriptor, "root_digest": hashlib.sha256(encoded).hexdigest()}
                    writer.execute("BEGIN IMMEDIATE")
                    writer.execute("UPDATE rhx_index_pages SET body=? WHERE id=?", (changed, self.page_id))
                    writer.execute("UPDATE rhx_index_pages SET body=? WHERE id=?",
                                   (changed_directory, directory_root["id"]))
                    writer.execute("UPDATE rhx_index_meta SET manifest=? WHERE singleton=1", (encoded,))
                    writer.execute("COMMIT")
                damaged_path.chmod(0o400)
                reader, bridge = _open(damaged_path)
                self.addCleanup(reader.close)
                try:
                    # All outer hashes are truthful for the deliberately bad
                    # last row. Returning only the FIRST row cannot hide it.
                    with self.assertRaisesRegex(sqlite3.DatabaseError, message):
                        _probe(bridge, descriptor, self.page_id, cursor=0, limit=1)
                    counters = self.assert_candidate_stats(bridge)
                    self.assertEqual(counters["graph_temporal_resident_objects"], 0)
                    self.assertEqual(counters["graph_owner_cache_entries"], 0)
                finally:
                    reader.close()

    @unittest.skipUnless(all(os.environ.get(key) for key in _ORIGINAL_ENV),
                         "requires separately bound original library for both-DSO isolation gate")
    def test_original_and_candidate_dsos_are_isolated_in_both_load_orders(self):
        for order in ("original,candidate", "candidate,original"):
            for survivor in ("original", "candidate"):
                with self.subTest(order=order, survivor=survivor):
                    result = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                        "--two-dso-worker", str(self.path), _json(self.descriptor), str(self.page_id), order, survivor],
                        capture_output=True, text=True, timeout=120, check=False)
                    self.assertEqual(result.returncode, 0, result.stderr[-8000:])
                    self.assertEqual(json.loads(result.stdout), {"order": order, "survivor": survivor,
                        "outputs_equal": True, "writes_denied": True, "original_unchanged": True})


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "--two-dso-worker":
        print(_json(_two_dso_worker(Path(sys.argv[2]), json.loads(sys.argv[3]), int(sys.argv[4]),
                                    sys.argv[5], sys.argv[6])))
    else:
        unittest.main()
