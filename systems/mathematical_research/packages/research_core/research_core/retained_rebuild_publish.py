"""Bounded build-only retirement, truthful introduction and immutable seal.

This does not delete a database, working database or external run. Native
publication has already made the constructed pages independently reopenable;
retiring its exact auxiliary tables is part of completing that same target.
There is no VACUUM, source activation, or success/failure scratch cleanup.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
from typing import Any, Mapping

from .json_support import canonical_json_bytes
from .native_store import validate_descriptor
from .retained_rebuild_contract import COMPLETION_SCHEMA, RebuildContractError, validate_completion
from .retained_rebuild_job import RetainedJob, atomic_snapshot
from .retained_rebuild_native import configured_profile_digest
from .retained_rebuild_runtime import JobLayout, _plain
from . import workspace_recovery as recovery
from . import workspace_schema as schema


# Names are owned by native bulk/reduction and Core run pump, not an open prefix
# selector. sqlite_sequence is SQLite's own schema and is never dropped here.
CONSTRUCTION_TABLES = (
    "rhx_bulk_work", "rhx_bulk_cursor", "rhx_bulk_output", "rhx_bulk_streams",
    "rhx_bulk_allocation", "rhx_bulk_manifest", "rhx_rebuild_fields", "rhx_rebuild_sources",
    "rhx_rebuild_lifetimes", "rhx_rebuild_json", "rhx_rebuild_pump_segments", "rhx_rebuild_runs",
    "rhx_bulk_packed_input", "rhx_bulk_packed_state", "rhx_bulk_packed_output", "rhx_bulk_packed_modes",
)


def _quote(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", value):
        raise RebuildContractError("construction schema identifier differs")
    return '"' + value + '"'


class PublicationStage:
    def __init__(self, job: RetainedJob, layout: JobLayout, frozen_extraction: Any,
                 descriptor: Mapping[str, Any] | None = None) -> None:
        self.job, self.layout, self.frozen = job, layout, frozen_extraction
        prior = job.state["components"].get("closure")
        native_profile = configured_profile_digest(job.connection, job.request["software"]["format_id"])
        if prior is None:
            if descriptor is None:
                raise RebuildContractError("publication lacks completed native descriptor")
            descriptor = validate_descriptor(descriptor, native_profile)
            created_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")

            def retain(_connection, _budget):
                state = dict(job.state)
                state["components"] = {**state["components"], "closure": {
                    "descriptor": descriptor, "table": 0, "retired_rows": 0,
                    "created_at": created_at, "published": False}}
                state.update(phase="closure", unit="closure_rows", completed_units=0, completed_bytes=0)
                return state

            job.run_unit(retain)
        else:
            validate_descriptor(prior["descriptor"], native_profile)
            if descriptor is not None and prior["descriptor"] != descriptor:
                raise RebuildContractError("completed native descriptor changed during closure")

    def step(self) -> bool:
        job = self.job
        if job.state["built"]:
            return True
        self.layout.require_disk_headroom(job.request)
        checkpoint = job.state["components"]["closure"]
        if checkpoint["table"] < len(CONSTRUCTION_TABLES):
            job.set_stage("build_cleanup")

            def retire(connection, budget):
                cursor = dict(job.state["components"]["closure"])
                table = CONSTRUCTION_TABLES[cursor["table"]]
                exists = connection.execute("SELECT type FROM sqlite_master WHERE name=?", (table,)).fetchone()
                if exists is not None:
                    if exists[0] != "table":
                        raise RebuildContractError("construction auxiliary is not its expected table")
                    columns = list(connection.execute(f"PRAGMA table_info({_quote(table)})"))
                    primary = [row[1] for row in sorted(columns, key=lambda row: row[5]) if row[5]]
                    if not primary:
                        raise RebuildContractError("construction table lacks its bounded key")
                    keys = ",".join(_quote(name) for name in primary)
                    connection.execute(f"DELETE FROM {_quote(table)} WHERE ({keys}) IN "
                        f"(SELECT {keys} FROM {_quote(table)} LIMIT ?)", (budget["max_units"],))
                    cursor["retired_rows"] += int(connection.execute("SELECT changes()").fetchone()[0])
                    if connection.execute(f"SELECT 1 FROM {_quote(table)} LIMIT 1").fetchone() is None:
                        connection.execute(f"DROP TABLE {_quote(table)}")
                        cursor["table"] += 1
                else:
                    cursor["table"] += 1
                state = dict(job.state)
                state["components"] = {**state["components"], "closure": cursor}
                state.update(phase="closure", unit="closure_rows", completed_units=cursor["retired_rows"])
                return state

            def observe_retirement():
                saved = job.state["components"]["closure"]
                job.observe({"unit": "closure_rows", "completed_units": saved["retired_rows"],
                    "total_units": None, "pending_units": None, "read_bytes": None, "written_bytes": None},
                    stage="build_cleanup", cleanup={"completed_tables": saved["table"], "total_tables": len(CONSTRUCTION_TABLES)})

            job.run_unit(retire, observation=observe_retirement)
            return False
        job.set_stage("publication")
        # The frozen lookup attachment is a construction input only. The final
        # exact Store schema explicitly forbids attachments.
        if any(row[1] == "rebuild_source" for row in job.connection.execute("PRAGMA database_list")):
            job.connection.execute("DETACH DATABASE rebuild_source")
        from .native_store_profile import publish_profile
        from .workspace_store import _validated_writer_epoch_tail
        source_file = Path(job.request["source"]["backup_root"]) / "workspace.sqlite3"
        with closing(schema.open_immutable_snapshot_connection(source_file)) as source:
            source.execute("BEGIN")
            source_schema = schema.verify_schema_contract(source, schema_version=12, allow_sealed_delete=True)
            metadata = dict(source.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())

            def publish(connection, _budget):
                from .retained_rebuild_execution import completion_execution

                execution = completion_execution(job)
                cursor = dict(job.state["components"]["closure"])
                tail = _validated_writer_epoch_tail(connection, project_id=job.request["source"]["project_id"])
                publish_profile(connection, source_metadata=metadata, source_schema=source_schema,
                    frozen_extraction=self.frozen, descriptor=cursor["descriptor"],
                    command_id="retained-rebuild:" + job.request["job_id"], actor="rebuild:" + job.request["job_id"],
                    writer_epoch=(int(tail["epoch"]) if tail is not None else 0) + 1,
                    created_at=cursor["created_at"], target_paths=self.layout.workspace)
                completion = validate_completion({
                    "schema": COMPLETION_SCHEMA, "job_id": job.request["job_id"], "request_sha256": job.request_sha256,
                    "source_manifest_sha256": job.request["source"]["manifest_sha256"],
                    "source_database_sha256": job.request["source"]["database_sha256"],
                    "source_commit": job.request["source"]["project_commit"], "target_commit": job.request["source"]["project_commit"] + 1,
                    "release_sha": job.request["software"]["release_sha"], "native_sha256": job.request["software"]["native_sha256"],
                    # Semantic projection stays bound to the request; the
                    # separate descriptor hash below binds the native profile.
                    "format_id": job.request["software"]["format_id"], "projection_digest": job.request["software"]["projection_digest"],
                    "index_descriptor_sha256": hashlib.sha256(canonical_json_bytes(cursor["descriptor"])).hexdigest(),
                    "index_root_digest": cursor["descriptor"]["root_digest"], "database_relative_path": "workspace/workspace.sqlite3",
                    **({"execution": execution} if execution is not None else {}),
                })
                cursor["published"] = True
                state = dict(job.state)
                state["components"] = {**state["components"], "closure": cursor}
                state.update(phase="built", built=True, completion=completion, completed_units=0, completed_bytes=0)
                return state

            job.run_unit(publish)
        try:
            atomic_snapshot(job.job_root / "completion.json", job.state["completion"])
        except Exception:
            job.diagnostics_complete = False  # Catalog remains authoritative.
        return True


def _sidecar_free(database: Path) -> None:
    if any(Path(str(database) + ending).exists() for ending in ("-wal", "-shm", "-journal")):
        raise RebuildContractError("sealed target still has SQLite sidecars")


def verify_sealed(layout: JobLayout) -> None:
    database = layout.workspace.database
    entry = _plain(database)
    if entry.st_mode & 0o222:
        raise RebuildContractError("retained target is not protected read-only")
    _sidecar_free(database)
    recovery._verify_windows_paths_write_denied((database,), deny_delete=False)
    with closing(schema.open_immutable_snapshot_connection(database)) as connection:
        connection.execute("BEGIN")
        # This retained construction admits schema12/root6 and preserves that
        # scientific contract. The current new-Store default may be newer.
        schema.verify_schema_contract(connection, schema_version=12, allow_sealed_delete=True)


def seal_target(job: RetainedJob, layout: JobLayout) -> None:
    """Persist seal intent, checkpoint/close, then protect the exact main file.

    A crash before protection is repaired by this same action. A stored seal
    intent alone never grants the public sealed result; verify_sealed does.
    """
    if not job.state["built"]:
        raise RebuildContractError("unbuilt target cannot be sealed")
    database = layout.workspace.database
    if not (_plain(database).st_mode & 0o222):
        verify_sealed(layout)
        job.state = {**job.state, "sealed": True, "phase": "sealed"}
        return
    job.set_stage("seal_checkpoint")
    job.stop.check()

    def intent(_connection, _budget):
        state = dict(job.state)
        cursor = {**state["components"]["closure"], "seal_requested": True}
        state["components"] = {**state["components"], "closure": cursor}
        # Actual immutable protection is checked after closing, not asserted in
        # an earlier transaction which could survive a failed chmod/checkpoint.
        return state

    job.run_unit(intent)
    checkpoint = tuple(job.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
    if len(checkpoint) != 3 or checkpoint[0] != 0 or checkpoint[1] != checkpoint[2]:
        raise RebuildContractError("target WAL checkpoint did not complete")
    if str(job.connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0]).casefold() != "delete":
        raise RebuildContractError("target did not reach sealed journal mode")
    job.set_stage("seal_protection")
    job.connection.close()
    _sidecar_free(database)
    before = _plain(database)
    recovery._make_owner_read_only(database)
    if os.name == "nt":
        recovery._apply_windows_write_deny(database, deny_delete=False)
    descriptor = os.open(database, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    recovery._fsync_directory(database.parent)
    after = _plain(database)
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
        raise RebuildContractError("retained database changed during protection")
    verify_sealed(layout)
    job.connection = schema.open_immutable_snapshot_connection(database)
    job.connection.execute("PRAGMA query_only=ON")
    job.state = {**job.state, "sealed": True, "phase": "sealed"}
