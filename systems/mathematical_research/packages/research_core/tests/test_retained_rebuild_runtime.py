"""Authored custody/budget guards; runtime execution belongs to staging."""

from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from research_core.json_support import canonical_json_bytes
from research_core.native_store import FORMAT_ID, bridge_for
from research_core.owner_content_projection import projection_profile_digest
from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_runtime import (
    ALGORITHM_ID, JobLayout, assembly_configuration, bind_manifest, native_configuration, open_target, read_request, resource_plan,
)
from test_retained_rebuild_job import request_fixture


class RetainedRuntimeTests(unittest.TestCase):
    def test_wrong_semantic_projection_rejects_before_target_effects(self):
        request = request_fixture()
        request["software"]["projection_digest"] = "0" * 64
        self.assertNotEqual(request["software"]["projection_digest"], projection_profile_digest())
        with tempfile.TemporaryDirectory(prefix="rh-retained-projection-") as temporary:
            root = Path(temporary).resolve()
            with self.assertRaisesRegex(RebuildContractError, "semantic projection"):
                JobLayout.open(root, request, create=True)
            self.assertEqual(list(root.iterdir()), [])
            database = root / "workspace.sqlite3"
            layout = SimpleNamespace(workspace=SimpleNamespace(database=database))
            with patch.dict(os.environ, {"RH_NATIVE_INDEX_SHA256": request["software"]["native_sha256"]}), \
                    patch("research_core.retained_rebuild_runtime.connect_working") as connect, \
                    patch("research_core.retained_rebuild_runtime.attach") as attach:
                with self.assertRaisesRegex(RebuildContractError, "semantic projection"):
                    open_target(layout, request, create=True)
                connect.assert_not_called()
                attach.assert_not_called()
            self.assertFalse(database.exists())
            self.assertEqual(list(database.parent.iterdir()), [])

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

    def test_sorted_v2_phase_budgets_reserve_shared_memory_and_legal_merge_heads(self):
        self.assertEqual(ALGORITHM_ID, "rhx-retained-bulk-sorted-v2")
        from research_core.retained_rebuild_run_pump import RunPump, _MAX_WORK_KEY, _OUTPUT

        # Native owns the actual allocation checks. This independent scalar
        # bound includes full legal windows, not the tiny fixture's short keys.
        self.assertEqual(_MAX_WORK_KEY, 2_000_256)
        self.assertEqual({len(RunPump._input_prefix(index)) for index in range(16)}, {11})
        self.assertEqual(len(_OUTPUT), 2)
        key, prefix, output = 2_000_256, 11, 2
        cursor_bound = lambda count: (1024 + (2 * output + 2) + (2 * key + 2)
            + count * (1024 + (2 * prefix + 2) + 2 * (2 * key + 2)))
        for memory, expected_fan_in in ((1536 * 1024 * 1024, 2), (6 * 1024 ** 3, 11)):
            request = request_fixture()
            request["resources"].update(workers=4, memory_bytes=memory)
            plan, pool = resource_plan(request), native_configuration(request)
            configuration = assembly_configuration(request)
            self.assertLessEqual(plan["native_bytes"] + 3 * plan["sqlite_cache_bytes"]
                                 + plan["run_cache_bytes"] + plan["transport_bytes"], memory)
            self.assertEqual(configuration["memory_bytes"], pool["memory_bytes"])
            self.assertEqual(plan["merge_fan_in"], expected_fan_in)
            self.assertEqual(plan["max_cursor_bytes"], cursor_bound(expected_fan_in))
            batch = plan["max_batch_bytes"]
            window = (prefix + key + 1024 + 4 * (4 * key + 1024) + 512 + 2 * key + 256
                      + batch + 4 * (batch // 16 + 1) + 2 * key + 4096)
            reserve = lambda count: (3 * batch + 8 * cursor_bound(count) + count * window
                                     + output + 1024 + 3 * key + batch)
            callback = plan["native_bytes"] - plan["native_cache_bytes"]
            self.assertLessEqual(reserve(expected_fan_in), callback)
            self.assertGreater(reserve(expected_fan_in + 1), callback)
            if memory == 6 * 1024 ** 3:
                self.assertEqual(reserve(11), 2_395_548_295)
                self.assertEqual(reserve(12), 2_585_466_358)
            self.assertLessEqual(plan["packed_target_bytes"] + 2_000_256 + 8_388_608 + 16, plan["max_batch_bytes"])
            self.assertLessEqual(pool["max_frame_payload"] + 128 + 36, plan["max_batch_bytes"])
        # Preparation-only requests can remain smaller. They do not silently
        # earn permission to start a construction whose worst legal frontier
        # cannot fit, including the old immutable tiny-v1 512-MiB request.
        for memory in (16 * 1024 * 1024, 512 * 1024 * 1024, 1024 * 1024 * 1024):
            request["resources"]["memory_bytes"] = memory
            self.assertGreater(native_configuration(request)["max_chunk_bytes"], 0)
            self.assertLess(resource_plan(request)["merge_fan_in"], 2)
            with self.assertRaisesRegex(RebuildContractError, "two legal merge heads") as caught:
                assembly_configuration(request)
            self.assertEqual(caught.exception.rebuild_reason, "resource_budget")
            self.assertEqual(caught.exception.rebuild_operation, "configure")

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
            request["software"]["projection_digest"] = projection_profile_digest()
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


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the exact staging-admitted native library")
class RetainedRuntimeNativeTests(unittest.TestCase):
    def test_native_startup_and_reopen_bind_distinct_semantic_and_physical_profiles(self):
        request = request_fixture()
        request["software"].update(native_sha256=os.environ["RH_NATIVE_INDEX_SHA256"],
                                   format_id=FORMAT_ID,
                                   projection_digest=projection_profile_digest())
        with tempfile.TemporaryDirectory(prefix="rh-retained-native-startup-") as temporary:
            root = Path(temporary).resolve()
            source, destination = root / "source", root / "job"
            source.mkdir()
            destination.mkdir()
            request["source"]["backup_root"] = str(source)
            layout = JobLayout.open(destination, request, create=True)
            connection = open_target(layout, request, create=True)
            try:
                bridge = bridge_for(connection)
                self.assertEqual(bridge.library_sha256, request["software"]["native_sha256"])
                physical_profile = bridge.profile_digest
                self.assertNotEqual(physical_profile, request["software"]["projection_digest"])
                state = tuple(connection.execute("SELECT * FROM rhx_rebuild_job").fetchone())
                self.assertFalse(connection.in_transaction)
            finally:
                connection.close()
            connection = open_target(layout, request, create=False)
            try:
                self.assertEqual(bridge_for(connection).profile_digest, physical_profile)
                self.assertEqual(tuple(connection.execute("SELECT * FROM rhx_rebuild_job").fetchone()), state)
                self.assertFalse(connection.in_transaction)
            finally:
                connection.close()
            # Even an actually admitted native physical digest is not a valid
            # substitute for the request's canonical semantic projection.
            changed = deepcopy(request)
            changed["software"]["projection_digest"] = physical_profile
            with patch("research_core.retained_rebuild_runtime.connect_working") as connect:
                with self.assertRaisesRegex(RebuildContractError, "semantic projection"):
                    open_target(layout, changed, create=False)
                connect.assert_not_called()
