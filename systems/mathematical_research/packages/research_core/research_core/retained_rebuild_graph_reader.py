"""Separately admitted graph-only reader over the same sealed target.

The original bridge remains the Store/provenance and semantic reader. This
reader owns a second immutable connection, never changes process environment,
and exposes only the existing bounded graph probe. Its caches are disposable;
the independent verifier database remains the sole durable progress owner.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from .json_support import canonical_json_bytes, loads_strict_json_object
from .native_store import FORMAT_ID, LEGACY_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID, NativeConnection, validate_descriptor
from .operation_timing import operation_timing_stage
from .retained_rebuild_contract import (
    EVALUATION_GRAPH_BINDING_SCHEMA, RebuildContractError, _HEX40, _HEX64,
    _SYMBOL, _hex, _object, request_digest, validate_id, validate_evaluation_binding,
)
from .retained_rebuild_runtime import ALGORITHM_ID, _plain


QUALIFICATION_SCHEMA = "research_core.retained_graph_reader_qualification.v1"
GRAPH_CONTRACT = "rhx.graph-probe.v1"
QUALIFICATION_SCOPES = ("equivalence", "immutability", "eviction", "error", "reopen", "dual_library_isolation")


def validate_graph_reader_qualification(value):
    row = _object(value, ("schema", "status", "reader_release_sha", "reader_native_sha256",
        "reader_software_receipt_sha256", "builder_native_sha256", "format_id", "algorithm_id",
        "projection_digest", "projection_profile_digest", "graph_probe_contract", "tests", "scopes"),
        "graph reader qualification")
    if (row["schema"] != QUALIFICATION_SCHEMA or row["status"] != "passed"
            or row["graph_probe_contract"] != GRAPH_CONTRACT):
        raise RebuildContractError("graph reader lacks a passing compatible qualification")
    _hex(row["reader_release_sha"], _HEX40, "qualified reader release")
    for key in ("reader_native_sha256", "reader_software_receipt_sha256", "builder_native_sha256",
                "projection_digest", "projection_profile_digest"):
        _hex(row[key], _HEX64, key)
    for key in ("format_id", "algorithm_id"):
        _hex(row[key], _SYMBOL, key)
    scopes = _object(row["scopes"], QUALIFICATION_SCOPES, "graph reader qualification scopes")
    if any(scopes[name] is not True for name in QUALIFICATION_SCOPES):
        raise RebuildContractError("graph reader qualification scope is incomplete")
    tests = _object(row["tests"], ("unit", "invocation_id", "result_sha256", "status", "exit_code", "process_free"),
                    "graph reader qualification terminal")
    _hex(tests["unit"], _SYMBOL, "qualification unit")
    validate_id(tests["invocation_id"], "qualification invocation")
    _hex(tests["result_sha256"], _HEX64, "qualification result")
    if (tests["status"] != "passed" or type(tests["exit_code"]) is not int or tests["exit_code"] != 0
            or tests["process_free"] is not True):
        raise RebuildContractError("graph reader qualification is not a process-free passing terminal")
    return loads_strict_json_object(canonical_json_bytes(row))


def admit_graph_reader(binding, request):
    """Authenticate fixed prepared siblings, not a caller-selected library path."""
    from .retained_rebuild_evaluation import _read_control
    from .owner_content_projection import projection_profile_digest

    binding = validate_evaluation_binding(binding)
    if (binding["schema"] != EVALUATION_GRAPH_BINDING_SCHEMA or binding["request_sha256"] != request_digest(request)
            or binding["job_id"] != request["job_id"]):
        raise RebuildContractError("separate graph reader requires its versioned evaluation binding")
    selected = binding["graph_reader"]
    tree = Path(__file__).resolve(strict=True).parents[5]
    if tree.name != "tree" or tree.parent.name != binding["evaluator_release_sha"]:
        raise RebuildContractError("graph admission is not in the prepared evaluator")
    root = tree.parent.parent / selected["release_sha"]
    for path in (tree.parent.parent, root, root / "tree"):
        entry = _plain(path, directory=True)
        if os.name != "posix" or entry.st_uid != 0 or entry.st_mode & 0o022:
            raise RebuildContractError("graph reader software custody differs")
    software, software_sha = _read_control(root / "software.json", immutable=False, maximum=256 * 1024)
    if (software.get("schema") != "wc.rh_staging_retained_rebuild_software.v1"
            or software.get("status") != "prepared" or software.get("release_sha") != selected["release_sha"]
            or software_sha != selected["software_receipt_sha256"]
            or software.get("native_sha256") != selected["native_sha256"]):
        raise RebuildContractError("graph reader differs from its prepared software")
    receipt, receipt_sha = _read_control(root / "graph-reader-qualification.json")
    receipt = validate_graph_reader_qualification(receipt)
    expected = {"reader_release_sha": selected["release_sha"], "reader_native_sha256": selected["native_sha256"],
        "reader_software_receipt_sha256": selected["software_receipt_sha256"],
        "builder_native_sha256": binding["native_sha256"], "format_id": binding["format_id"],
        "algorithm_id": request["software"]["algorithm_id"], "projection_digest": request["software"]["projection_digest"]}
    if (receipt_sha != selected["qualification_sha256"] or any(receipt[name] != value for name, value in expected.items())
            or expected["builder_native_sha256"] != request["software"]["native_sha256"]
            or expected["format_id"] not in (LEGACY_FORMAT_ID, FORMAT_ID, POSTING_SEGMENT_FORMAT_ID)
            or expected["format_id"] != request["software"]["format_id"]
            or expected["algorithm_id"] != ALGORITHM_ID or expected["projection_digest"] != projection_profile_digest()):
        raise RebuildContractError("graph reader qualification differs from the original artifact or reader")
    capabilities = software.get("capabilities")
    if not isinstance(capabilities, dict) or any(capabilities.get(name) != expected[name]
            for name in ("algorithm_id", "projection_digest")):
        raise RebuildContractError("graph reader prepared format or projection differs")
    native_format = capabilities.get("format_id")
    readable = capabilities.get("readable_format_ids", [native_format])
    # Each prepared producer advertises exactly its supported historical readers.
    # Qualification still binds the single selected artifact and profile.
    allowed = {
        LEGACY_FORMAT_ID: ([LEGACY_FORMAT_ID],),
        FORMAT_ID: ([FORMAT_ID], [LEGACY_FORMAT_ID, FORMAT_ID]),
        POSTING_SEGMENT_FORMAT_ID: ([LEGACY_FORMAT_ID, FORMAT_ID, POSTING_SEGMENT_FORMAT_ID],),
    }.get(native_format, ())
    if readable not in allowed or expected["format_id"] not in readable:
        raise RebuildContractError("graph reader prepared readable formats differ")
    library = root / "librh_index_engine_prototype.so"
    entry = _plain(library)
    if os.name != "posix" or entry.st_uid != 0 or entry.st_mode & 0o222:
        raise RebuildContractError("graph reader library is not protected by its custodian")
    return library, receipt


class GraphReader:
    """Graph-only interface; no Store operations or mutable target connection."""
    def __init__(self, layout, request, binding, descriptor):
        from .retained_rebuild_evaluation import _bind_files, _retained_profile_for_format

        self.binding = validate_evaluation_binding(binding)
        library, receipt = admit_graph_reader(self.binding, request)
        self._posting_segments = receipt["format_id"] == POSTING_SEGMENT_FORMAT_ID
        self.layout = layout
        self.descriptor = validate_descriptor(descriptor, receipt["projection_profile_digest"])
        if hashlib.sha256(canonical_json_bytes(self.descriptor)).hexdigest() != self.binding["index_descriptor_sha256"]:
            raise RebuildContractError("graph reader descriptor differs from its sealed artifact")
        self._descriptor_json = json.dumps(self.descriptor, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        _bind_files(layout, self.binding)
        # Do not use the ordinary workspace opener: it intentionally attaches
        # the ORIGINAL library selected by the unmodified process environment.
        self.connection = sqlite3.connect(layout.workspace.database.as_uri() + "?mode=ro&immutable=1",
            uri=True, timeout=0, isolation_level=None)
        try:
            self.connection.row_factory = sqlite3.Row
            for pragma in ("foreign_keys=ON", "busy_timeout=0", "trusted_schema=OFF", "query_only=ON"):
                self.connection.execute("PRAGMA " + pragma)
            # Fixed additional 8-MiB page cache, counted with native cache/RSS
            # in staging admission; never another full request-sized allowance.
            self.connection.execute("PRAGMA cache_size=-8192")
            self._bridge = NativeConnection(self.connection,
                library_binding=(str(library), self.binding["graph_reader"]["native_sha256"]))
            self.library_sha256 = self._bridge.library_sha256
            self.profile_digest = _retained_profile_for_format(self._bridge, receipt["format_id"])
            if (self.library_sha256 != self.binding["graph_reader"]["native_sha256"]
                    or self.profile_digest != receipt["projection_profile_digest"]):
                raise RebuildContractError("loaded graph reader differs from qualification")
            self.connection.execute("BEGIN")
            self.guard()
        except BaseException:
            self.connection.close()
            raise

    def guard(self):
        from .retained_rebuild_evaluation import _bind_files

        _bind_files(self.layout, self.binding)
        databases = tuple(self.connection.execute("PRAGMA database_list"))
        main = [row[2] for row in databases if row[1] == "main"]
        if (not self.connection.in_transaction or self.connection.execute("PRAGMA query_only").fetchone()[0] != 1
                or self.connection.execute("SELECT 1 FROM sqlite_temp_master WHERE name NOT GLOB 'sqlite_*' LIMIT 1").fetchone()
                or any(row[1] not in ("main", "temp") for row in databases) or len(main) != 1
                or Path(main[0]).resolve(strict=True) != self.layout.workspace.database.resolve(strict=True)):
            raise RebuildContractError("graph reader lost its isolated read-only snapshot")

    def audit_graph_probe(self, request):
        self.guard()
        allowed = {"audit_graph_roots", "audit_graph_node", "audit_graph_inventory"}
        if self._posting_segments:
            allowed.update(("audit_graph_posting_roots", "audit_graph_posting_history"))
        if not isinstance(request, Mapping) or request.get("op") not in allowed:
            raise ValueError("unknown native graph audit operation")
        # This exact immutable graph receipt is its own authority, not an
        # ordinary Store reader/profile-adoption grant. The native graph owner
        # checks the complete closed request and bounded limits. No other read
        # or mutation operation can pass this interface.
        with operation_timing_stage("native_read"):
            row = self._bridge.connection.execute("SELECT rhx_read(?,?)", (self._descriptor_json,
                json.dumps(dict(request), ensure_ascii=False, separators=(",", ":"), allow_nan=False))).fetchone()
            return loads_strict_json_object(row[0])

    def close(self):
        self.connection.close()
