"""Incremental composition of independent retained rebuild qualifications.

The input custodian supplies an already pinned original backup and the sealed
candidate. This module never uses construction facts to derive expected index
contents. It opens a *fresh* canonical extractor in the separate verifier DB,
then composes independent semantics, graph closure, scientific preservation and
CAS/fence coverage. The build completion is an identity, not a proof of success.

The execution owner holds source/target read snapshots and a writable verifier
transaction, commits each returned unit, and installs its progress/stop route.
No method commits, publishes, changes permissions, or calls Store.verify_integrity.
Byte budgets bound chunk reads; canonical source authentication units retain
their explicit admission/pending-byte contract. Runtime/scale bounds require
staging evidence; these counters do not establish such a bound by themselves.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import ExitStack, nullcontext
import hashlib
from pathlib import Path
import sqlite3
import stat
import time

from .json_support import canonical_json_bytes, loads_strict_json_bytes
from .owner_content_projection import projection_profile_digest
from .retained_rebuild_contract import POSTING_GRAPH_PHASES
from .retained_rebuild_verify import RetainedVerifier, VerificationError, admit_derivation_boundary


VERSION = 1
PHASES = ("input", "derive", "relation", "content", "timeline", "graph", "preservation", "cas", "complete")
_BINDING = frozenset({"request_sha256", "completion_sha256", "target_descriptor",
    "project_id", "source_cut", "target_cut", "target_root_identity", "extraction_closure_sha256",
    "filesystem_capability_sha256"})


class QualificationError(VerificationError):
    """Safe composition/binding diagnostic, without scientific contents."""


def _fail(message):
    raise QualificationError(message)


def _raw(value):
    return canonical_json_bytes(value)


def _load(value):
    return loads_strict_json_bytes(bytes(value))


def _sha(value):
    return hashlib.sha256(_raw(value)).hexdigest()


def _digest(value):
    if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        _fail("qualification digest is not canonical SHA-256")
    return value


def _file(connection):
    databases = list(connection.execute("PRAGMA database_list"))
    if any(row[1] not in {"main", "temp"} for row in databases):
        _fail("qualification connections cannot have attached databases")
    main = [row[2] for row in databases if row[1] == "main"]
    if len(main) != 1 or not main[0]:
        _fail("qualification requires three file-backed databases")
    path = Path(main[0])
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        _fail("qualification database is not an ordinary single-link file")
    return {"path": str(path.resolve(strict=True)), "device": info.st_dev, "inode": info.st_ino,
            "size": info.st_size, "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
            "mode": info.st_mode, "links": info.st_nlink}


class RetainedQualification:
    """An attempt-neutral handle; the SQLite checkpoint is the only cursor owner.

    ``completion`` is the contract owner's canonical completion object.
    ``introduction`` is the candidate's witness, independently admitted here
    against completed source authentication; it is never trusted as an oracle.
    ``extraction_closure_sha256`` binds the original admitted frozen extraction
    artifact used in publication, not this verifier's private work tables.
    The custodian must authenticate that artifact before supplying its digest.
    """

    @classmethod
    def open(cls, source_connection, target_connection, verifier_connection, *, index,
             binding, source_binding, completion, introduction, manifest, target_root, hash_step,
             frozen_extraction, cas_capability, evaluation=None, graph_reader=None):
        return cls(source_connection, target_connection, verifier_connection, index=index,
                   binding=binding, source_binding=source_binding, completion=completion,
                   introduction=introduction, manifest=manifest, target_root=target_root, hash_step=hash_step,
                   frozen_extraction=frozen_extraction, cas_capability=cas_capability, evaluation=evaluation, graph_reader=graph_reader)

    def __init__(self, source_connection, target_connection, verifier_connection, *, index,
                 binding, source_binding, completion, introduction, manifest, target_root, hash_step,
                 frozen_extraction, cas_capability, evaluation=None, graph_reader=None):
        from .retained_rebuild_contract import validate_completion, validate_evaluation_binding
        from .retained_rebuild_source import SourceExtractor
        from .retained_rebuild_graph_verify import RetainedGraphVerifier
        from .workspace_paths import WorkspacePaths

        self.source, self.target, self.db = source_connection, target_connection, verifier_connection
        self.index, self.hash_step, self.manifest = index, hash_step, manifest
        self.frozen_extraction, self.cas_capability = frozen_extraction, _load(_raw(cas_capability))
        if not isinstance(binding, Mapping) or set(binding) != _BINDING:
            _fail("qualification binding fields differ")
        self.binding, self.source_binding = _load(_raw(binding)), _load(_raw(source_binding))
        self.completion, self.introduction = validate_completion(completion), _load(_raw(introduction))
        self.evaluation = None if evaluation is None else validate_evaluation_binding(evaluation)
        self.graph_reader = graph_reader
        if graph_reader is not None or self.evaluation is not None and "graph_reader" in self.evaluation:
            from .retained_rebuild_graph_reader import GraphReader
            if (not isinstance(graph_reader, GraphReader) or self.evaluation is None
                    or "graph_reader" not in self.evaluation or graph_reader.binding != self.evaluation
                    or _raw(graph_reader.descriptor) != _raw(binding["target_descriptor"])
                    or graph_reader.library_sha256 != self.evaluation["graph_reader"]["native_sha256"]
                    or graph_reader.profile_digest != self.index.profile_digest):
                _fail("separate graph reader differs from its exact evaluation")
        self.capability_sha256 = (binding["filesystem_capability_sha256"] if self.evaluation is None
                                  else self.evaluation["filesystem_capability_sha256"])
        if self.evaluation is not None:
            self._bind_evaluation()
        self.paths = WorkspacePaths.from_root(target_root)
        for name in ("request_sha256", "completion_sha256", "target_root_identity", "extraction_closure_sha256",
                     "filesystem_capability_sha256"):
            _digest(binding[name])
        if _sha(self.cas_capability) != self.capability_sha256:
            _fail("filesystem capability differs from the independently admitted exact artifact")
        if (type(binding["source_cut"]) is not int or binding["source_cut"] < 0
                or type(binding["target_cut"]) is not int or binding["target_cut"] != binding["source_cut"] + 1
                or type(binding["project_id"]) is not str or not binding["project_id"]):
            _fail("qualification project or introduction horizon differs")
        self._pins = {"source": _file(self.source), "target": _file(self.target)}
        workspace = _file(self.db)
        if len({(item["device"], item["inode"]) for item in (*self._pins.values(), workspace)}) != 3:
            _fail("qualification workspace must be separate from both artifacts")
        if (self._pins["target"]["path"] != str(self.paths.database.resolve(strict=True))
                or self.paths.root_identity != binding["target_root_identity"]):
            _fail("qualification target physical root differs")
        self._guard()
        self._bind_completion()
        identity = {"version": VERSION, "binding": self.binding, "source": self.source_binding,
                    "introduction_sha256": _sha(self.introduction), "pins": self._pins,
                    "cas_capability": self.cas_capability}
        if self.evaluation is not None:
            identity["evaluation"] = self.evaluation
        self.db.execute("SAVEPOINT retained_qualification_open")
        try:
            self.db.execute("CREATE TABLE IF NOT EXISTS rq_state(singleton INTEGER PRIMARY KEY CHECK(singleton=1),"
                            "identity BLOB NOT NULL,state BLOB NOT NULL)")
            row = self.db.execute("SELECT identity FROM rq_state WHERE singleton=1").fetchone()
            if row is None:
                # A builder database or detached component checkpoint cannot be
                # adopted as fresh independent expectations under a new stamp.
                if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                        "(name GLOB 'rv_*' OR name GLOB 'rebuild_*' OR name GLOB 'rgv_*' "
                        "OR name GLOB 'rr_preservation_*' OR name GLOB 'rcv_*') LIMIT 1").fetchone():
                    _fail("qualification requires a fresh independent workspace")
                self.db.execute("INSERT INTO rq_state VALUES(1,?,?)", (_raw(identity), _raw({
                    "phase": "input", "units": 0, "components": {}, "source_authenticated_sha256": None,
                    "introduction_authenticated": False, "qualification_sha256": None})))
            elif bytes(row[0]) != _raw(identity):
                _fail("qualification checkpoint belongs to another request, completion or artifact")
            self.semantic = RetainedVerifier(self.db, {name: binding[name] for name in (
                "request_sha256", "target_descriptor", "project_id", "source_cut", "target_cut")})
            self.extractor = SourceExtractor(self.source, self.db,
                {"request_sha256": binding["request_sha256"], "source": self.source_binding},
                hash_step=lambda state, chunk, final: hash_step(self.db, state, chunk, final))
            self.graph = RetainedGraphVerifier(self.db, {name: binding[name] for name in (
                "request_sha256", "target_descriptor", "project_id", "target_cut")})
            self.preservation = self.cas = None
            self.db.execute("RELEASE retained_qualification_open")
        except BaseException as primary:
            self._rollback_savepoint("retained_qualification_open", primary)
            raise

    def _rollback_savepoint(self, name, primary):
        # A cleanup failure must not replace the scientific/native failure.
        # The caller still owns final rollback/connection recovery.
        for statement in ("ROLLBACK TO ", "RELEASE "):
            try:
                self.db.execute(statement + name)
            except BaseException:
                primary.add_note("qualification savepoint cleanup failed; caller transaction recovery required")

    def _bind_evaluation(self):
        row = self.evaluation
        if (row["action"] != "evaluation-qualify"
                or row["request_sha256"] != self.binding["request_sha256"]
                or row["completion_sha256"] != self.binding["completion_sha256"]
                or row["job_id"] != self.completion["job_id"]
                or row["index_descriptor_sha256"] != _sha(self.binding["target_descriptor"])
                or row["native_sha256"] != self.index.bridge.library_sha256
                or row["format_id"] != self.completion["format_id"]):
            _fail("independent evaluator differs from the original completed native artifact")

    def _guard(self):
        from .retained_rebuild_extraction import FrozenExtraction

        if any(not connection.in_transaction for connection in (self.source, self.target, self.db)):
            _fail("qualification requires held artifact snapshots and caller workspace transaction")
        if any(connection.row_factory is not sqlite3.Row for connection in (self.source, self.target, self.db)):
            _fail("qualification requires SQLite Row records")
        if any(connection.execute("SELECT 1 FROM sqlite_temp_master WHERE name NOT GLOB 'sqlite_*' LIMIT 1").fetchone()
               for connection in (self.source, self.target, self.db)):
            _fail("qualification connections cannot have TEMP objects shadowing canonical owners")
        if any(connection.execute("PRAGMA query_only").fetchone()[0] != 1 for connection in (self.source, self.target)):
            _fail("qualification artifacts must be read-only")
        if self.db.execute("PRAGMA query_only").fetchone()[0] != 0:
            _fail("qualification workspace must be writable")
        if self.index.connection is not self.target or _raw(self.index.descriptor) != _raw(self.binding["target_descriptor"]):
            _fail("qualification native reader differs from the sealed target")
        if self.graph_reader is not None:
            self.graph_reader.guard()
        for name, connection in (("source", self.source), ("target", self.target)):
            if _file(connection) != self._pins[name]:
                _fail("qualification artifact changed since admission")
        if self.paths.root_identity != self.binding["target_root_identity"]:
            _fail("qualification target root identity differs")
        self.paths.revalidate_physical(require_root=True, require_database=True)
        if not isinstance(self.frozen_extraction, FrozenExtraction):
            _fail("qualification requires the authenticated frozen extraction owner")
        provenance = self.frozen_extraction.publication_source_tail()
        if (provenance["request_sha256"] != self.binding["request_sha256"]
                or provenance["closure_sha256"] != self.binding["extraction_closure_sha256"]):
            _fail("qualification frozen extraction provenance differs")

    def _bind_completion(self):
        from .retained_rebuild_native import configured_profile_digest

        row, binding, source = self.completion, self.binding, self.source_binding
        # A retained completion identifies its own physical format. A newer
        # dual-profile runtime must not reinterpret that history as its current
        # construction profile, nor admit an arbitrary descriptor profile.
        try:
            profile_digest = configured_profile_digest(self.target, row["format_id"])
        except (KeyError, ValueError):
            _fail("completion native format is not admitted by the loaded runtime")
        if (_sha(row) != binding["completion_sha256"] or row["request_sha256"] != binding["request_sha256"]
                or row["source_manifest_sha256"] != source["manifest_sha256"]
                or row["source_database_sha256"] != source["database_sha256"]
                or row["source_commit"] != binding["source_cut"] or row["target_commit"] != binding["target_cut"]
                or source["project_commit"] != binding["source_cut"] or source["project_id"] != binding["project_id"]
                or row["index_descriptor_sha256"] != _sha(binding["target_descriptor"])
                or row["index_root_digest"] != binding["target_descriptor"].get("root_digest")
                or row["projection_digest"] != projection_profile_digest()
                or binding["target_descriptor"].get("projection_profile_digest") != profile_digest
                or self.index.profile_digest != profile_digest
                or row["native_sha256"] != self.index.bridge.library_sha256):
            _fail("completion differs from the exact request, source or native target")

    def _state(self):
        state = _load(self.db.execute("SELECT state FROM rq_state WHERE singleton=1").fetchone()[0])
        if set(state) != {"phase", "units", "components", "source_authenticated_sha256",
                          "introduction_authenticated", "qualification_sha256"} or state["phase"] not in PHASES:
            _fail("qualification checkpoint has an invalid shape")
        return state

    def _save(self, state):
        self.db.execute("UPDATE rq_state SET state=? WHERE singleton=1", (_raw(state),))

    def _source_closed(self, state):
        source = self.extractor._load_state()
        if (source["phase"] != "complete" or any(source[name] is not True for name in (
                "genesis_complete", "journal_prefix_complete", "source_authentication_complete", "capture_complete"))
                or source["next_sequence"] != self.binding["source_cut"] + 1
                or source["predecessor_digest"] != self.source_binding["transition_head_digest"]
                or self.db.execute("SELECT 1 FROM rebuild_source_chunk LIMIT 1").fetchone()):
            _fail("independent source authentication is not closed")
        state["source_authenticated_sha256"] = _sha({"contract": "retained-independent-source.v1",
            "request_sha256": self.binding["request_sha256"], "source": self.source_binding})
        self._admit_introduction()
        state["introduction_authenticated"] = True

    def _admit_introduction(self):
        from . import native_store_profile as profile, workspace_schema as schema, workspace_store as store
        from .native_store import validate_descriptor

        intro, source = self.introduction, self.source_binding
        if (set(intro) != profile._WITNESS_FIELDS or intro["contract_version"] != 1
                or type(intro["contract_version"]) is not int or intro["profile"] != profile.TAG
                or intro["format_id"] != self.completion["format_id"]
                or intro["native_sha256"] != self.index.bridge.library_sha256
                or intro["request_sha256"] != self.binding["request_sha256"]
                or intro["extraction_closure_sha256"] != self.binding["extraction_closure_sha256"]
                or intro["source_schema_contract"] != schema.registered_schema_contract(12)):
            _fail("introduction differs from admitted format, extraction or runtime")
        for intro_name, source_name in (("project_id", "project_id"), ("source_project_commit", "project_commit"),
                ("source_root_digest", "root_digest"), ("source_transition_head_digest", "transition_head_digest"),
                ("canonical_authority_digest", "canonical_authority_digest")):
            if _raw(intro[intro_name]) != _raw(source[source_name]):
                _fail("introduction differs from independently authenticated source")
        descriptor = validate_descriptor(intro["initial_index_descriptor"], self.index.profile_digest)
        if descriptor["generation"] != 1 or _raw(descriptor) != _raw(self.binding["target_descriptor"]):
            _fail("introduction is not the exact initial native descriptor")
        physical = profile.physical_contract(self.target, allow_sealed_delete=True)
        if intro["target_schema_contract"] != profile.contract_value(physical):
            _fail("introduction physical schema differs")
        metadata = self.source.execute("SELECT schema_version,root_digest_version FROM main.workspace_metadata WHERE singleton=1").fetchone()
        if source["project_commit"]:
            dependency = self.source.execute("SELECT current_dependency_root_digest,current_dependency_entry_count,"
                "capture_coverage_root_digest,capture_coverage_entry_count FROM main.transition_journal WHERE sequence_no=?",
                (source["project_commit"],)).fetchone()
            if dependency is None:
                _fail("authenticated source tail is absent")
            dependency = dict(dependency)
        else:
            dependency = {"current_dependency_root_digest": store._CURRENT_DEPENDENCY_EMPTY_ROOT,
                "current_dependency_entry_count": 0, "capture_coverage_root_digest": store._capture_coverage_empty_root(source["project_id"]),
                "capture_coverage_entry_count": 0}
        tail = {name: source[name] for name in ("project_id", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest")}
        tail.update(dict(metadata), **dependency)
        if _raw(intro["source_tail"]) != _raw(tail):
            _fail("introduction source tail differs from independent authentication")
        if _raw(self.frozen_extraction.publication_source_tail()["source_tail"]) != _raw(tail):
            _fail("frozen extraction tail differs from independent authentication")
        request = profile._job_request(self.target, self.binding["request_sha256"], tail, self.index.bridge,
                                       format_id=intro["format_id"])
        if (_raw(request["source"]) != _raw(self.source_binding)
                or request["software"]["filesystem_capability_sha256"] != self.binding["filesystem_capability_sha256"]
                or request["software"]["release_sha"] != self.completion["release_sha"]):
            _fail("persisted request differs from qualification inputs or filesystem admission")
        if "execution" in self.completion:
            from .retained_rebuild_execution import verify_completion_execution
            verify_completion_execution(self.completion, request, self.paths.root.parent)

    def _preservation(self, state):
        if not state["introduction_authenticated"] or not state["source_authenticated_sha256"]:
            _fail("scientific preservation requires independently authenticated inputs")
        if self.preservation is not None and not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rr_preservation_checkpoint'").fetchone():
            self.preservation = None
        if self.preservation is None:
            from .retained_rebuild_preservation import ScientificPreservationVerifier
            binding = {name: self.binding[name] for name in (
                "request_sha256", "project_id", "source_cut", "target_cut", "target_root_identity")}
            binding.update(source_authenticated_sha256=state["source_authenticated_sha256"],
                           introduction_sha256=_sha(self.introduction))
            self.preservation = ScientificPreservationVerifier(self.source, self.target, self.db,
                binding=binding, introduction=self.introduction)
            return self.preservation.initialize()
        return None

    def _cas(self):
        if self.cas is not None and not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rcv_state'").fetchone():
            self.cas = None
        if self.cas is None:
            from .retained_rebuild_cas_verify import CasCoverageVerifier
            binding = {name: self.binding[name] for name in ("request_sha256", "completion_sha256", "target_root_identity")}
            binding["manifest_sha256"] = self.source_binding["manifest_sha256"]
            binding["filesystem_capability"] = self.cas_capability
            binding["filesystem_capability_sha256"] = self.capability_sha256
            self.cas = CasCoverageVerifier(self.db, binding=binding, manifest=self.manifest,
                target_root=self.paths.root, hash_step=self.hash_step)
            return self.cas.initialize()
        return None

    def status(self):
        """Read persisted progress; never advance work or infer missing success."""
        self._guard()
        state = self._state()
        component = state["components"].get(state["phase"], {})
        subphase, work = self._work(state["phase"], component)
        return {"contract": "research_core.retained_qualification.v1", "phase": state["phase"],
            "subphase": subphase, "checkpoint_sequence": state["units"], "work": work,
            "components": state["components"],
            "request_sha256": self.binding["request_sha256"], "completion_sha256": self.binding["completion_sha256"],
            "qualification_complete": state["phase"] == "complete", "qualification_sha256": state["qualification_sha256"]}

    @staticmethod
    def _work(phase, component):
        """Logical completed work, never wrapper calls or invented I/O totals.

        Byte counters are compared/extracted payload bytes, not disk I/O or DB
        allocation. Null means that owner does not expose that measurement.
        Per-component counters remain available for richer operator readback.
        """
        work = {"unit": "unknown", "completed_units": 0, "total_units": None,
                "pending_units": None, "read_bytes": None, "written_bytes": None}
        subphase = component.get("phase", phase)
        if phase == "input":
            progress = component.get("source_progress", {})
            subphase = progress.get("phase", subphase)
            work.update(unit="consumed_source_projections", completed_units=component.get("sources", 0),
                        read_bytes=component.get("field_bytes", 0))
            if component.get("input_prefix") is True:
                subphase = "field_prefix"
            elif subphase == "journals":
                work.update(unit="authenticated_journal_rows", completed_units=progress.get("authenticated_journal_prefix", 0),
                            total_units=progress.get("journal_total"))
            elif subphase == "source_authentication":
                authentication = progress.get("source_authentication", {})
                subphase += ":" + authentication.get("phase", "pending")
                work.update(unit="authenticated_source_units",
                    completed_units=progress.get("authentication_units", authentication.get("completed_units", 0)),
                    read_bytes=progress.get("authentication_bytes", authentication.get("completed_bytes")))
            elif subphase == "captures":
                capture = progress.get("capture_replay", {})
                subphase += ":" + capture.get("phase", "pending")
                work.update(unit="replayed_capture_units",
                    completed_units=component.get("capture_units_completed", 0),
                    read_bytes=component.get("capture_bytes_completed", 0))
        elif phase == "derive":
            counter, unit, total = {
                "derive_relation": ("relation_fact_visits", "derived_source_facts", None),
                "derive_selections": ("selections_complete", "derived_selections", component.get("selections")),
                "derive_spans": ("span_rows", "derived_interval_rows", component.get("span_rows_total")),
                "normalize_expected": ("expected_normalized_rows", "normalized_interval_rows", component.get("span_rows")),
            }.get(subphase, (None, "unknown", None))
            if type(component.get(counter)) is int:
                work.update(unit=unit, completed_units=component[counter], total_units=total)
        elif phase == "relation":
            work.update(unit="compared_relation_rows", completed_units=component.get("observed_relation_rows", 0),
                        read_bytes=component.get("descriptor_bytes", 0))
        elif phase == "content":
            work.update(unit="compared_content_items", completed_units=component.get("observed_content_items", 0),
                        read_bytes=component.get("observed_content_bytes", 0))
        elif phase == "timeline":
            subphase = component.get("timeline_phase", subphase)
            if subphase in {"terms", "targets", "fragments"}:
                counter = {"terms": "timeline_terms", "targets": "timeline_targets", "fragments": "actual_raw_intervals"}[subphase]
                # Legacy checkpoints retain the old cumulative export count,
                # but do not acquire invented local prefixes or denominators.
                work.update(unit="observed_timeline_rows",
                            completed_units=component.get(counter, component.get("observed_timeline_rows", 0)))
            elif subphase == "normalize" and type(component.get("actual_normalized_rows")) is int:
                work.update(unit="normalized_interval_rows", completed_units=component["actual_normalized_rows"],
                            total_units=component.get("actual_raw_intervals"))
            elif subphase == "compare":
                work.update(unit="compared_intervals", completed_units=component.get("compared_intervals", 0),
                            total_units=component.get("expected_normalized_intervals"))
            elif subphase == "endpoint" and type(component.get("endpoint_sources_complete")) is int:
                work.update(unit="checked_endpoint_sources", completed_units=component["endpoint_sources_complete"],
                            total_units=component.get("sources"))
        elif phase == "graph":
            if subphase in POSTING_GRAPH_PHASES:
                work.update(unit="checked_graph_rows", completed_units=component["posting_rows_checked"],
                            total_units=component["posting_rows_total"])
            elif subphase == "walk":
                # The frontier grows as references are discovered; discovered
                # object count is not a final total or remaining-work bound.
                work.update(unit="checked_graph_objects", completed_units=component.get("objects_checked", 0))
            elif subphase == "coverage":
                work.update(unit="checked_temporal_edges", completed_units=component.get("edges_checked", 0),
                            total_units=component.get("incoming_edges"))
            elif subphase in ("domains", "heads", "events", "root_intervals", "targets"):
                count, domain = {
                    "domains": ("domains_checked", None), "heads": ("heads_checked", "heads"),
                    "events": ("events_checked", "events"), "root_intervals": ("root_records_checked", "temporal_roots"),
                    "targets": ("targets_checked", "targets"),
                }[subphase]
                # Old checkpoints lacking an additive diagnostic counter remain
                # unknown, not an invented zero completed against a known total.
                if type(component.get(count)) is int:
                    total = component.get("domains_total") if domain is None else (component.get("domain_totals") or {}).get(domain)
                    work.update(unit="checked_graph_rows", completed_units=component[count], total_units=total)
            elif subphase == "inventory":
                table = component.get("table", "pages")
                subphase += ":" + table
                work.update(unit="checked_inventory_" + table, completed_units=component.get("inventory_" + table, 0),
                            total_units=component.get("pages" if table == "pages" else "blobs"))
        elif phase == "preservation":
            work.update(unit="compared_scientific_cells", completed_units=component.get("cells", 0),
                        read_bytes=component.get("bytes", 0))
        elif phase == "cas":
            # CAS includes namespace entries as well as body hashes. Expose the
            # owner's exact counters; do not turn phase calls into file counts.
            if subphase == "hash":
                work.update(unit="hashed_cas_files", completed_units=component.get("hashed_files", 0),
                            total_units=component.get("expected_files"), read_bytes=component.get("hashed_bytes"))
            elif subphase == "fence":
                work.update(unit="compared_fence_bytes", completed_units=component.get("fence_offset", 0),
                            total_units=component.get("fence_observed_bytes_total"), read_bytes=component.get("fence_offset", 0))
            elif subphase == "inventory":
                work.update(unit="observed_cas_files", completed_units=component.get("observed_files", 0),
                            total_units=component.get("expected_files"))
            elif subphase == "closure":
                work.update(unit="rechecked_cas_objects", completed_units=component.get("closure_checked", 0),
                            total_units=component.get("closure_objects_total"))
            elif subphase == "expectations":
                work.update(unit="consumed_cas_inventory_records", completed_units=component.get("inventory_records_consumed", 0),
                            total_units=component.get("inventory_records_total"))
            elif subphase == "directives":
                subphase += ":" + str(component.get("directives_consumed", 0))
                work.update(unit="consumed_fence_digests", completed_units=component.get("current_directive_digests_consumed", 0),
                            total_units=component.get("current_directive_digests_total"))
        elif phase == "complete":
            work.update(unit="qualified_artifacts", completed_units=1, total_units=1, pending_units=0)
        if work["total_units"] is not None and work["pending_units"] is None:
            work["pending_units"] = max(0, work["total_units"] - work["completed_units"])
        return subphase, work

    def step(self, budget, *, graph_completion=None, input_completion=None, stop_before=None):
        """One bounded component call and its successor commit in one transaction."""
        if stop_before is not None:
            if self.evaluation is None or self.evaluation["action"] != "evaluation-qualify":
                _fail("derivation boundary is only an evaluator invocation policy")
            admit_derivation_boundary(self.db, stop_before)
        self._guard()
        if not isinstance(budget, Mapping) or set(budget) - {"max_units", "max_bytes", "deadline_monotonic", "stop_requested"}:
            _fail("qualification budget fields differ")
        if any(type(budget.get(name)) is not int or budget[name] < 1 for name in ("max_units", "max_bytes")):
            _fail("qualification unit and byte budgets must be positive")
        if budget["max_bytes"] < 4:
            _fail("qualification byte budget must fit one UTF-8 scalar")
        deadline, stopped = budget.get("deadline_monotonic"), budget.get("stop_requested")
        if deadline is not None and (type(deadline) not in (int, float) or not 0 < deadline < float("inf")):
            _fail("qualification deadline is invalid")
        if stopped is not None and not callable(stopped):
            _fail("qualification stop check must be callable")
        if graph_completion is not None and not callable(graph_completion):
            _fail("graph completion context must be callable")
        if input_completion is not None and not callable(input_completion):
            _fail("input completion context must be callable")
        if (deadline is not None and time.monotonic() >= deadline) or (stopped is not None and stopped()):
            return {**self.status(), "stopped": True}
        state = self._state()
        if state["phase"] == "complete":
            return self.status()
        units, byte_limit = budget["max_units"], budget["max_bytes"]
        if state["phase"] == "graph" and byte_limit < 1024:
            return {**self.status(), "required_bytes": 1024, "pending_unit": "native_graph_page"}
        if state["phase"] == "cas" and byte_limit < 8192:
            return {**self.status(), "required_bytes": 8192, "pending_unit": "cas_directory_page"}
        # Only this known bounded component may finish an admitted native
        # response and its scalar checkpoint after the target or requested stop.
        # The graph owner checks stop/deadline before every next probe/fact.
        # Source authentication and all other components stay interruptible.
        # Input may enter the same protection later, only after admitting its
        # bounded lexical prefix. ExitStack keeps it through the scalar save
        # and status read, including on errors, never through another input unit.
        completion = graph_completion if state["phase"] == "graph" and graph_completion is not None else nullcontext
        with completion(), ExitStack() as contexts:
            prefix_completion = (None if input_completion is None else
                lambda: contexts.enter_context(input_completion()))
            return self._step_component(state, budget, prefix_completion=prefix_completion, stop_before=stop_before)

    def _step_component(self, state, budget, *, prefix_completion=None, stop_before=None):
        units, byte_limit = budget["max_units"], budget["max_bytes"]
        deadline, stopped = budget.get("deadline_monotonic"), budget.get("stop_requested")
        options = {"deadline_monotonic": deadline, "stop_requested": stopped}
        self.db.execute("SAVEPOINT retained_qualification_step")
        try:
            phase, done = state["phase"], False
            if phase == "input":
                result = self.semantic.input_step(self.extractor, budget, prefix_completion=prefix_completion)
                prior_input = state["components"].get("input", {})
                previous = prior_input.get("source_progress", {})
                capture = result.get("source_progress", {}).get("capture_replay", {})
                result["capture_units_completed"] = prior_input.get("capture_units_completed", 0) + capture.get("units", 0)
                result["capture_bytes_completed"] = prior_input.get("capture_bytes_completed", 0) + capture.get("bytes", 0)
                progress = {**previous, **result.get("source_progress", {})}
                if progress:
                    result["source_progress"] = progress
                done = result["phase"] != "input"
                if done:
                    self._source_closed(state)
            elif phase == "derive":
                result = self.semantic.derive_step(max_units=units,
                    **({} if stop_before is None else {"stop_before": stop_before}), **options)
                done = result["phase"] == "observe"
            elif phase == "relation":
                result = self.semantic.observe_relation_step(self.index, limit=min(units, 128),
                    limit_bytes=min(byte_limit, 65536))
                done = result["relation_done"]
            elif phase == "content":
                result = self.semantic.observe_content_step(self.index, limit_bytes=min(byte_limit, 65536))
                done = result["content_done"]
            elif phase == "timeline":
                result = self.semantic.observe_timeline_step(self.index, limit=min(units, 128), max_units=units, **options)
                done = result["semantic_complete"]
            elif phase == "graph":
                result = self.graph.step(self.index if self.graph_reader is None else self.graph_reader, max_units=units, limit=min(units, 128),
                    byte_limit=min(byte_limit, 16 * 1024 * 1024), **options)
                done = result["complete_graph"]
            elif phase == "preservation":
                result = self._preservation(state)
                if result is None:
                    result = self.preservation.step(max_bytes=byte_limit, max_cells=units,
                        stop_requested=lambda: (stopped is not None and stopped()) or
                            (deadline is not None and time.monotonic() >= deadline))
                done = result["done"]
            else:
                result = self._cas()
                if result is None:
                    result = self.cas.step(budget)
                done = result["complete_cas"]
            state["components"][phase] = result
            state["units"] += 1
            if done:
                state["phase"] = PHASES[PHASES.index(phase) + 1]
            if state["phase"] == "complete":
                if (not self.semantic.progress()["semantic_complete"] or not self.graph.progress()["complete_graph"]
                        or not state["components"]["preservation"]["done"]
                        or not state["components"]["cas"]["complete_cas"] or not state["introduction_authenticated"]):
                    _fail("qualification components are not all independently complete")
                qualified = {"contract": "research_core.retained_qualification.v1",
                    "binding": self.binding, "source_authenticated_sha256": state["source_authenticated_sha256"],
                    "introduction_sha256": _sha(self.introduction), "components": state["components"]}
                if self.graph_reader is not None:
                    # The specialized reader is evidence provenance, not the
                    # native identity in the unchanged construction completion.
                    from .retained_rebuild_contract import evaluation_binding_digest
                    qualified["evaluation_binding_sha256"] = evaluation_binding_digest(self.evaluation)
                state["qualification_sha256"] = _sha(qualified)
            self._guard()
            self._save(state)
            self.db.execute("RELEASE retained_qualification_step")
        except BaseException as primary:
            self._rollback_savepoint("retained_qualification_step", primary)
            # Constructors may have succeeded inside the rejected savepoint.
            self.preservation = self.cas = None
            raise
        return self.status()
