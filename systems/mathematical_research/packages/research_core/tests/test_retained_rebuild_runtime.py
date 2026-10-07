"""Authored custody/budget guards; runtime execution belongs to staging."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from research_core.json_support import canonical_json_bytes
from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_runtime import JobLayout, bind_manifest, native_configuration, read_request
from test_retained_rebuild_job import request_fixture


class RetainedRuntimeTests(unittest.TestCase):
    def test_pool_budgets_partition_aggregate_without_scientific_field_limit(self):
        request = request_fixture()
        request["resources"].update(workers=4, memory_bytes=1024 * 1024 * 1024)
        config = native_configuration(request)
        self.assertEqual(config["workers"], 4)
        self.assertLess(config["memory_bytes"], request["resources"]["memory_bytes"])
        self.assertLessEqual(config["max_response_bytes"], 64 * 1024 * 1024)
        self.assertLessEqual(config["max_batch_input"], config["max_response_bytes"])
        self.assertGreater(config["max_inflight"], 1)
        self.assertGreater(config["max_chunk_bytes"], 0)
        self.assertNotIn("max_field_bytes", config)
        tiny = deepcopy(request)
        tiny["resources"]["memory_bytes"] = 1
        with self.assertRaises(RebuildContractError):
            native_configuration(tiny)

    def test_manifest_binding_rejects_changed_scalar_or_active_writer(self):
        request = request_fixture()
        source = request["source"]
        manifest = SimpleNamespace(manifest_sha256=source["manifest_sha256"],
            sqlite_sha256=source["database_sha256"], created_at=source["captured_at"],
            store=SimpleNamespace(project_id=source["project_id"], project_commit_id=source["project_commit"],
                project_root_digest=source["root_digest"], transition_head=source["transition_head_digest"],
                canonical_authority_digest=source["canonical_authority_digest"],
                current_writer_epoch=None, writer_lifecycle="quiesced"))
        bind_manifest(request, manifest)
        for name, value in (("project_commit_id", source["project_commit"] + 1),
                            ("current_writer_epoch", 1), ("writer_lifecycle", "active")):
            changed = deepcopy(manifest)
            setattr(changed.store, name, value)
            with self.subTest(name=name), self.assertRaises(RebuildContractError):
                bind_manifest(request, changed)

    def test_request_read_is_bounded_and_job_never_nests_in_input(self):
        with tempfile.TemporaryDirectory(prefix="rh-retained-runtime-") as temporary:
            root = Path(temporary).resolve()
            source = root / "source"
            source.mkdir()
            request = request_fixture()
            request["source"]["backup_root"] = str(source)
            path = root / "request.json"
            path.write_bytes(canonical_json_bytes(request))
            self.assertEqual(read_request(path), request)
            nested = source / "job"
            nested.mkdir()
            with self.assertRaises(RebuildContractError):
                JobLayout.open(nested, request, create=True)
            self.assertFalse((nested / "workspace").exists())
            path.write_bytes(b" " * (32 * 1024 + 1))
            with self.assertRaises(RebuildContractError):
                read_request(path)
