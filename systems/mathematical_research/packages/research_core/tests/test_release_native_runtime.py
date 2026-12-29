from __future__ import annotations

import hashlib
import importlib.util
import io
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import FrozenInstanceError
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from research_core import mission_bridge_worker as worker
from research_core import release_native_runtime as runtime
from research_core.json_support import canonical_json_bytes
from research_core.owner_content_projection import projection_profile_digest


REPO_ROOT = Path(__file__).resolve().parents[5]
SPEC = importlib.util.spec_from_file_location("rh_mission_native_runtime_tool", REPO_ROOT / "scripts/tools/rh_mission.py")
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)


class ReleaseNativeRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / ("a" * 40)
        (self.root / "native").mkdir(parents=True)
        self.library = self.root / runtime.LIBRARY_NAME
        self.library.write_bytes(b"sealed-runtime-admission-fixture")
        self.digest = hashlib.sha256(self.library.read_bytes()).hexdigest()
        self.binding = {"schema": runtime.SCHEMA, "release_sha": self.root.name,
                        "library": runtime.LIBRARY_NAME, "library_sha256": self.digest,
                        "qualification_sha256": "b" * 64}
        self.record = self.root / runtime.BINDING_NAME
        self._write_binding(self.binding)
        self.library.chmod(0o444)
        (self.root / "native").chmod(0o555)
        self.root.chmod(0o555)
        # The unprivileged staging fixture cannot own /tmp as root. Only that
        # OS custody check is replaced; ordinary/no-link/mode/hash checks run.
        self.custody = patch.object(runtime.native_store, "_admission_custody")
        self.custody_mock = self.custody.start()
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
        self.custody.stop()
        self.root.chmod(0o755)
        (self.root / "native").chmod(0o755)
        for path in (self.record, self.library):
            if path.exists():
                path.chmod(0o600)
        self.temporary.cleanup()

    def _write_binding(self, value):
        if self.root.exists():
            self.root.chmod(0o755)
        if self.record.exists():
            self.record.chmod(0o600)
        self.record.write_bytes(canonical_json_bytes(value))
        self.record.chmod(0o444)
        self.root.chmod(0o555)

    def _assert_runtime(self):
        self.assertEqual(os.environ["RH_NATIVE_INDEX_LIBRARY"], str(self.library))
        self.assertEqual(os.environ["RH_NATIVE_INDEX_SHA256"], self.digest)
        self.assertFalse(any(key in os.environ for key in runtime._ADMISSION_ENV))

    def _compatible_binding(self):
        return {**self.binding, "schema": runtime.COMPATIBLE_SCHEMA,
                "compatibility": {"mode": runtime.native_store.INSTALLED_COMPATIBILITY_MODE,
                    "producer_native_sha256": "d" * 64, "format_id": runtime.native_store.LEGACY_FORMAT_ID,
                    "projection_digest": projection_profile_digest(),
                    "projection_profile_digest": "c" * 64, "qualification_sha256": "e" * 64}}

    def _segment_binding(self):
        native = runtime.native_store
        compat = self._compatible_binding()["compatibility"] | {
            "mode": native.INSTALLED_SEGMENT_UPGRADE_MODE, "format_id": native.POSTING_SEGMENT_FORMAT_ID,
            "projection_profile_digest": "5" * 64, "legacy_format_id": native.LEGACY_FORMAT_ID,
            "legacy_projection_profile_digest": "6" * 64, "predecessor_format_id": native.PREDECESSOR_FORMAT_ID,
            "predecessor_projection_profile_digest": "7" * 64, "predecessor_native_sha256": "8" * 64}
        return self.binding | {"schema": runtime.POSTING_SEGMENT_SCHEMA, "compatibility": compat,
            "qualification_sha256": compat["qualification_sha256"]}

    def test_segment_package_identifies_earlier_producer_and_delegated_writer(self):
        native = runtime.native_store
        val = self._segment_binding()
        compat = val["compatibility"]
        self._write_binding(val)
        with runtime.release_native_environment(self.root):
            self._assert_runtime()
            conf = native._INSTALLED_RUNTIME_COMPATIBILITY.get()
            self.assertIs(type(conf), native.InstalledPostingSegmentUpgrade)
            self.assertEqual(conf.predecessor_native_sha256, "8" * 64)
            self.assertEqual(conf.producer_native_sha256, "d" * 64)
        for changed in (val | {"schema": runtime.PROFILE_UPGRADE_SCHEMA},
                     val | {"qualification_sha256": "0" * 64},
                     val | {"compatibility": compat | {"predecessor_native_sha256": self.digest}},
                     val | {"compatibility": compat | {"predecessor_projection_profile_digest": "6" * 64}},
                     val | {"compatibility": {k:v for k,v in compat.items() if k!="predecessor_native_sha256"}}):
            self._write_binding(changed)
            with self.assertRaises(ValueError):
                with runtime.release_native_environment(self.root):
                    self.fail("invalid posting segment release admitted")

    @unittest.skipUnless(sys.platform == "linux", "Linux forked Mission bridge")
    def test_bridge_pins_exact_v4_code_and_leaves_no_request_scope_or_descriptor(self):
        native = runtime.native_store
        self._write_binding(self._segment_binding())
        loaded = []

        def load(path):
            self.assertTrue(os.path.samefile(path, self.library))
            loaded.append(path)
            return handle

        def prepare():
            self.assertEqual(dict(os.environ), {})
            self.assertIsNone(native._REQUEST_LIBRARY_ADMISSION.get())
            self.assertIsNone(native._INSTALLED_RUNTIME_COMPATIBILITY.get())
            self.assertFalse(os.path.exists(loaded[0]))
            return 1

        hook = Mock(side_effect=prepare)
        handle = SimpleNamespace(rhx_prepare_run_hints=hook)
        with patch.object(worker, "_RELEASE_ROOT", self.root), \
                patch.object(worker.ctypes, "CDLL", side_effect=load) as loader:
            self.assertIs(worker._prepare_run_hints(), handle)
            loader.assert_called_once()
        hook.assert_called_once_with()
        self.assertEqual((hook.argtypes, hook.restype), ((), worker.ctypes.c_int))
        # Preloading must not waive admission at the next dispatch.
        self.library.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "sealed"):
            with runtime.release_native_environment(self.root):
                self.fail("a modified library reached dispatch")

    @unittest.skipUnless(sys.platform == "linux", "Linux forked Mission bridge")
    def test_optional_inventory_hook_only_receives_installed_scope_and_cannot_grant_it(self):
        native = runtime.native_store
        pin = "f" * 64
        binding = self._segment_binding() | {"frozen_ordinary_owner_set_sha256": pin}
        self._write_binding(binding)
        loaded = []

        def load(path):
            self.assertTrue(os.path.samefile(path, self.library))
            loaded.append(path)
            return handle

        def inventory():
            self.assertFalse(os.path.exists(loaded[-1]))
            self._assert_runtime()
            self.assertEqual(os.environ[runtime._OWNER_ENV[0]], str(self.root / runtime.FROZEN_OWNER_SET_NAME))
            self.assertEqual(os.environ[runtime._OWNER_ENV[1]], pin)
            return 1

        hints = Mock(return_value=1)
        parse = Mock(side_effect=inventory)
        handle = SimpleNamespace(rhx_prepare_run_hints=hints, rhx_prepare_ordinary_inventory=parse)
        with patch.object(worker, "_RELEASE_ROOT", self.root), patch.object(worker.ctypes, "CDLL", side_effect=load):
            self.assertIs(worker._prepare_run_hints(), handle)
            parse.assert_called_once_with()
            self.assertEqual((parse.argtypes, parse.restype), ((), worker.ctypes.c_int))
            self.assertEqual(dict(os.environ), {})
            self.assertIsNone(native._REQUEST_LIBRARY_ADMISSION.get())
            self.assertIsNone(native._INSTALLED_RUNTIME_COMPATIBILITY.get())
            for failure in (0, OSError("optional hook failed")):
                handle.rhx_prepare_ordinary_inventory = Mock(side_effect=[failure])
                self.assertIs(worker._prepare_run_hints(), handle)
                handle.rhx_prepare_ordinary_inventory.assert_called_once_with()
            del handle.rhx_prepare_ordinary_inventory
            self.assertIs(worker._prepare_run_hints(), handle)
            self.assertEqual(hints.call_count, 4)
            handle.rhx_prepare_ordinary_inventory = parse
            self._write_binding(self._segment_binding())
            with patch.dict(os.environ, dict.fromkeys(runtime._OWNER_ENV, "ambient")):
                self.assertIs(worker._prepare_run_hints(), handle)
            parse.assert_called_once_with()
            self._write_binding(binding | {"library_sha256": "1" * 64})
            self.assertIsNone(worker._prepare_run_hints())
            parse.assert_called_once_with()
            with self.assertRaisesRegex(ValueError, "digest"):
                with runtime.release_native_environment(self.root):
                    self.fail("a prepared inventory cannot authorize a changed native library")

    @unittest.skipUnless(sys.platform == "linux", "Linux forked Mission bridge")
    def test_bridge_skips_unbound_legacy_invalid_conflicting_and_unavailable_hints(self):
        segment = self._segment_binding()
        with patch.object(worker, "_RELEASE_ROOT", self.root), \
                patch.object(worker.ctypes, "CDLL") as loader:
            for binding in (self.binding, self._compatible_binding(), segment | {"library_sha256": "0" * 64}):
                self._write_binding(binding)
                self.assertIsNone(worker._prepare_run_hints())
            self._write_binding(segment)
            with patch.dict(os.environ, {"RH_NATIVE_INDEX_WRITER_ADMISSION": "staging"}):
                self.assertIsNone(worker._prepare_run_hints())
            with patch.object(worker, "_RELEASE_ROOT", self.root.parent):
                self.assertIsNone(worker._prepare_run_hints())
            loader.assert_not_called()
            unavailable = Mock(return_value=0)
            loader.side_effect = [OSError("unavailable"), object(), SimpleNamespace(rhx_prepare_run_hints=unavailable)]
            for _ in range(3):
                self.assertIsNone(worker._prepare_run_hints())
            unavailable.assert_called_once_with()
        self.assertEqual(dict(os.environ), {})
        self.assertIsNone(runtime.native_store._REQUEST_LIBRARY_ADMISSION.get())
        self.assertIsNone(runtime.native_store._INSTALLED_RUNTIME_COMPATIBILITY.get())

    @unittest.skipUnless(sys.platform == "linux", "Linux forked Mission bridge")
    def test_bridge_staging_requires_existing_v4_writer_admission(self):
        native = runtime.native_store
        root = self.root.parent
        explicit = dict(zip(runtime._LIBRARY_ENV, (str(self.library), self.digest)))
        grant = self._segment_binding()["compatibility"] | {
            "schema": native.SEGMENT_WRITER_ADMISSION_SCHEMA,
            "mode": "posting_segment_derivative_read_write", "writer_native_sha256": self.digest,
            "target": {"workspace_root": str(root), "database_path": str(root / "workspace.sqlite3"),
                       "project_id": "fixture", "root_identity": "fixture", "workspace_identity": [1, 2],
                       "database_identity": [3, 4]}}
        record = root / "writer.json"
        body = canonical_json_bytes(grant)
        record.write_bytes(body)
        record.chmod(0o444)
        with patch.object(worker, "_RELEASE_ROOT", root), patch.dict(os.environ, explicit), \
                patch.object(worker.ctypes, "CDLL") as loader:
            self.assertIsNone(worker._prepare_run_hints())
            os.environ.update(RH_NATIVE_INDEX_WRITER_ADMISSION=str(record),
                              RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256="0" * 64)
            self.assertIsNone(worker._prepare_run_hints())
            loader.assert_not_called()
            os.environ["RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256"] = hashlib.sha256(body).hexdigest()
            loader.return_value.rhx_prepare_run_hints.return_value = 1
            with patch.dict(os.environ, dict.fromkeys(runtime._OWNER_ENV, "ambient")):
                self.assertIs(worker._prepare_run_hints(), loader.return_value)
            loader.return_value.rhx_prepare_ordinary_inventory.assert_not_called()
            loader.return_value.rhx_prepare_run_hints.assert_called_once_with()
            self.assertFalse((root / "workspace.sqlite3").exists())

    def test_same_v4_writer_admits_only_qualified_prior_v4_genesis(self):
        native = runtime.native_store
        donor = "7" * 64
        original = "d" * 64
        predecessor = "8" * 64
        material = self._compatible_binding()["compatibility"] | {
            "mode": native.INSTALLED_SEGMENT_COMPATIBLE_MODE, "format_id": native.POSTING_SEGMENT_FORMAT_ID,
            "projection_profile_digest": "5" * 64, "legacy_format_id": native.LEGACY_FORMAT_ID,
            "legacy_projection_profile_digest": "6" * 64, "predecessor_format_id": native.PREDECESSOR_FORMAT_ID,
            "predecessor_projection_profile_digest": "7" * 64, "predecessor_native_sha256": predecessor,
            "v4_genesis_producer_sha256s": [donor],
        }
        value = self.binding | {"schema":runtime.POSTING_SEGMENT_SCHEMA, "compatibility":material,
                                "qualification_sha256":material["qualification_sha256"]}
        self._write_binding(value)
        with runtime.release_native_environment(self.root):
            conf = native._INSTALLED_RUNTIME_COMPATIBILITY.get()
            self.assertEqual(conf.v4_genesis_producer_sha256s, (donor,))
            bridge = SimpleNamespace(library_sha256=self.digest, profile_digest=conf.projection_profile_digest,
                format_id=conf.format_id, legacy_profile_digest=conf.legacy_projection_profile_digest,
                predecessor_profile_digest=conf.predecessor_projection_profile_digest, installed_compatibility=conf)
            for eligible in (original, self.digest):
                native.validate_reader_for_producer(bridge, eligible)
            native.validate_reader_for_producer(bridge, donor, genesis_format_id=native.POSTING_SEGMENT_FORMAT_ID)
            for who, form in ((donor, None), (donor, native.PREDECESSOR_FORMAT_ID), (donor,native.LEGACY_FORMAT_ID),
                    (predecessor,native.POSTING_SEGMENT_FORMAT_ID), ("c" * 64,native.POSTING_SEGMENT_FORMAT_ID)):
                with self.assertRaisesRegex(ValueError, "producer differs"):
                    native.validate_reader_for_producer(bridge, who, genesis_format_id=form)
        for malformed in ([], None, donor, ["7"], [donor, donor], [self.digest], [original], [predecessor]):
            self._write_binding(value | {"compatibility": material | {"v4_genesis_producer_sha256s": malformed}})
            with self.assertRaisesRegex(ValueError,"exact v4 genesis"):
                with runtime.release_native_environment(self.root):
                    self.fail("unqualified producer declaration accepted")

    def test_installed_v2_contract_is_closed_and_keeps_v1_scope(self):
        native = runtime.native_store
        value = self._compatible_binding()
        self._write_binding(value)
        with runtime.release_native_environment(self.root):
            self._assert_runtime()
            binding = native._INSTALLED_RUNTIME_COMPATIBILITY.get()
            bridge = SimpleNamespace(library_sha256=self.digest, profile_digest="c" * 64,
                legacy_profile_digest="c" * 64, format_id=native.LEGACY_FORMAT_ID,
                reader_admission=None, writer_admission=None, installed_compatibility=binding)
            native.validate_reader_for_producer(bridge, "d" * 64)
            native.validate_reader_for_producer(bridge, self.digest)
            with self.assertRaisesRegex(ValueError, "producer differs"):
                native.validate_reader_for_producer(bridge, "f" * 64)
            for field, changed in (("library_sha256", "f" * 64), ("profile_digest", "f" * 64)):
                prior = getattr(bridge, field)
                setattr(bridge, field, changed)
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, "loaded projection differs"):
                    native.validate_reader_for_producer(bridge, "d" * 64)
                setattr(bridge, field, prior)
            bridge.writer_admission = {"not": "an installed grant"}
            with self.assertRaisesRegex(ValueError, "mutually exclusive"):
                native.validate_reader_for_producer(bridge, "d" * 64)
        for field, changed in (("mode", "derivative_read_write"), ("format_id", "unknown"),
                ("producer_native_sha256", "bad"), ("projection_digest", "f" * 64),
                ("projection_profile_digest", "bad"), ("qualification_sha256", "")):
            self._write_binding({**value, "compatibility": {**value["compatibility"], field: changed}})
            with self.subTest(field=field), self.assertRaises(ValueError):
                with runtime.release_native_environment(self.root):
                    self.fail("invalid installed compatibility was admitted")
        for changed in ({**value, "compatibility": {**value["compatibility"], "any_producer": True}},
                        {key: item for key, item in value.items() if key != "compatibility"},
                        {**value, "schema": runtime.SCHEMA}):
            self._write_binding(changed)
            with self.assertRaises(ValueError):
                with runtime.release_native_environment(self.root):
                    self.fail("open or mismatched descriptor shape was admitted")
        self._write_binding(value)
        for key in runtime._ADMISSION_ENV:
            with patch.dict(os.environ, {key: "ambient-staging-grant"}), self.assertRaises(ValueError):
                with runtime.release_native_environment(self.root):
                    self.fail("installed release inherited staging permission")
        self._write_binding(self.binding)
        with runtime.release_native_environment(self.root):
            self.assertIsNone(native._INSTALLED_RUNTIME_COMPATIBILITY.get())
            bridge = SimpleNamespace(library_sha256=self.digest, reader_admission=None, writer_admission=None)
            with self.assertRaisesRegex(ValueError, "differs"):
                native.validate_reader_for_producer(bridge, "d" * 64)

    def test_installed_v2_scope_is_immutable_isolated_and_restored(self):
        native = runtime.native_store
        value = self._compatible_binding()
        self._write_binding(value)
        with self.assertRaisesRegex(RuntimeError, "dispatch failed"):
            with runtime.release_native_environment(self.root):
                binding = native._INSTALLED_RUNTIME_COMPATIBILITY.get()
                with self.assertRaises(FrozenInstanceError):
                    binding.producer_native_sha256 = "f" * 64
                value["compatibility"]["producer_native_sha256"] = "f" * 64
                self.assertEqual(binding.producer_native_sha256, "d" * 64)
                # Uninstalled nested dispatch cannot borrow installed authority.
                with runtime.release_native_environment(Path(self.temporary.name)):
                    self.assertIsNone(native._INSTALLED_RUNTIME_COMPATIBILITY.get())
                    self._assert_runtime()
                self.assertIs(native._INSTALLED_RUNTIME_COMPATIBILITY.get(), binding)
                # Likewise v1 never borrows a surrounding v2 declaration.
                self._write_binding(self.binding)
                with runtime.release_native_environment(self.root):
                    self.assertIsNone(native._INSTALLED_RUNTIME_COMPATIBILITY.get())
                self.assertIs(native._INSTALLED_RUNTIME_COMPATIBILITY.get(), binding)
                raise RuntimeError("dispatch failed")
        self.assertIsNone(native._INSTALLED_RUNTIME_COMPATIBILITY.get())
        self.assertEqual(dict(os.environ), {})

    def test_installed_v3_explicit_dual_profile_is_closed_and_schema_bound(self):
        native = runtime.native_store
        prior = self._compatible_binding()
        value = {**prior, "schema": runtime.PROFILE_UPGRADE_SCHEMA,
            "compatibility": {**prior["compatibility"],
                "mode": native.INSTALLED_PROFILE_UPGRADE_MODE, "format_id": native.FORMAT_ID,
                "projection_profile_digest": "f" * 64, "legacy_format_id": native.LEGACY_FORMAT_ID,
                "legacy_projection_profile_digest": "c" * 64}}
        self._write_binding(value)
        with runtime.release_native_environment(self.root):
            self._assert_runtime()
            binding = native._INSTALLED_RUNTIME_COMPATIBILITY.get()
            self.assertIs(type(binding), native.InstalledRuntimeProfileUpgrade)
            self.assertEqual((binding.legacy_format_id, binding.legacy_projection_profile_digest,
                binding.format_id, binding.projection_profile_digest),
                (native.LEGACY_FORMAT_ID, "c" * 64, native.FORMAT_ID, "f" * 64))
            with self.assertRaises(FrozenInstanceError):
                binding.legacy_projection_profile_digest = "0" * 64
        self.assertIsNone(native._INSTALLED_RUNTIME_COMPATIBILITY.get())
        # Neither existing release schema can silently gain successor authority;
        # likewise v3 cannot hide an old same-format declaration.
        variants = [{**value, "schema": runtime.COMPATIBLE_SCHEMA},
                    {**value, "schema": runtime.SCHEMA},
                    {**prior, "schema": runtime.PROFILE_UPGRADE_SCHEMA}]
        for change in ({"legacy_format_id": "unknown"}, {"legacy_projection_profile_digest": "bad"},
                {"legacy_projection_profile_digest": "f" * 64}, {"format_id": native.LEGACY_FORMAT_ID},
                {"mode": native.INSTALLED_COMPATIBILITY_MODE}, {"auto_adopt": True}):
            variants.append({**value, "compatibility": {**value["compatibility"], **change}})
        variants.append({**value, "compatibility": {key: item for key, item in value["compatibility"].items()
                                                    if key != "legacy_projection_profile_digest"}})
        for changed in variants:
            self._write_binding(changed)
            with self.subTest(value=changed), self.assertRaises(ValueError):
                with runtime.release_native_environment(self.root):
                    self.fail("mismatched or open profile-upgrade declaration was admitted")
            self.assertIsNone(native._INSTALLED_RUNTIME_COMPATIBILITY.get())
            self.assertEqual(dict(os.environ), {})

    def test_cleared_host_and_opening_cli_dispatch_receive_only_bound_runtime(self):
        for verb, owner in (("host-bridge", "_run_host_bridge"),
                            ("owner-genesis", "_run_owner_genesis"),
                            ("owner-initialize-scientific-context", "_run_owner_scientific_context_initialization")):
            with self.subTest(verb=verb):
                def dispatched(*_args, **_kwargs):
                    self._assert_runtime()
                    return {}
                arguments = [verb, "--request", "unused.json", "--format", "json"]
                if verb == "host-bridge":
                    arguments += ["--response", "unused-response.json"]
                with patch.object(TOOL, "REPO_ROOT", self.root), patch.object(TOOL, owner, side_effect=dispatched), \
                        patch.object(TOOL, "_bridge_response_path", return_value=self.root / "unused-response.json"), \
                        patch.object(TOOL, "_emit"):
                    self.assertEqual(TOOL.main(arguments), 0)
                self.assertFalse(any(key in os.environ for key in runtime._LIBRARY_ENV))
        self.assertTrue(self.custody_mock.called)

    def test_dispatch_failure_restores_environment_and_identical_explicit_selection(self):
        explicit = dict(zip(runtime._LIBRARY_ENV, (str(self.library), self.digest)))
        with patch.dict(os.environ, explicit), patch.object(TOOL, "REPO_ROOT", self.root), \
                patch.object(TOOL, "_run_owner_genesis", side_effect=ValueError("fixture failure")), \
                patch.object(TOOL, "_emit"):
            self.assertEqual(TOOL.main(["owner-genesis", "--request", "unused.json"]), 2)
            self.assertEqual({key: os.environ.get(key) for key in explicit}, explicit)

    def test_discovery_feed_cli_keeps_qualified_legacy_reader_scope(self):
        from research_core import discovery_feed as feed
        from research_core.mission_interface import MissionInterface
        native = runtime.native_store
        prior = self._compatible_binding()
        self._write_binding({**prior, "schema": runtime.PROFILE_UPGRADE_SCHEMA,
            "compatibility": {**prior["compatibility"],
                "mode": native.INSTALLED_PROFILE_UPGRADE_MODE, "format_id": native.FORMAT_ID,
                "projection_profile_digest": "f" * 64, "legacy_format_id": native.LEGACY_FORMAT_ID,
                "legacy_projection_profile_digest": "c" * 64}})
        canonical = Path(self.temporary.name) / ("b" * 40)
        output = Path(self.temporary.name) / "feed"
        service = object()

        def require_legacy_reader():
            self._assert_runtime()
            bridge = SimpleNamespace(library_sha256=self.digest, profile_digest="f" * 64,
                legacy_profile_digest="c" * 64, format_id=native.FORMAT_ID,
                reader_admission=None, writer_admission=None,
                installed_compatibility=native._INSTALLED_RUNTIME_COMPATIBILITY.get())
            # A bare library/SHA environment cannot read this different producer.
            native.validate_reader_for_producer(bridge, "d" * 64)

        def open_source(workspace, project, mission, *, canonical_repo_root):
            require_legacy_reader()
            self.assertEqual((workspace, project, mission), (output / "source", "project.fixture", "mission.fixture"))
            self.assertEqual(canonical_repo_root, canonical)
            return service

        arguments = ["run", "--workspace-root", str(output / "source"),
            "--project-id", "project.fixture", "--mission-id", "mission.fixture",
            "--source-mode", "sealed_read", "--canonical-root", str(canonical),
            "--admin-socket", str(output / "admin.sock"), "--state", str(output / "state.json"),
            "--progress-log", str(output / "progress.jsonl"), "--max-pages", "1", "--format", "json"]
        for fails in (False, True):
            with self.subTest(source_read_fails=fails):
                def advance(selected, **kwargs):
                    self.assertIs(selected, service)
                    require_legacy_reader()
                    if fails:
                        raise ValueError("bounded source read failed")
                    return {"complete": True, "state": "complete", "pages_committed": 1, "sources_processed": 1}
                with patch.object(feed, "REPO_ROOT", self.root), \
                        patch.object(MissionInterface, "open_sealed_read_only", side_effect=open_source) as opened, \
                        patch.object(feed, "advance_feed", side_effect=advance) as advanced, \
                        patch("socket.socket"), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(feed.main(arguments), 1 if fails else 0)
                    opened.assert_called_once()
                    advanced.assert_called_once()
                self.assertIsNone(native._INSTALLED_RUNTIME_COMPATIBILITY.get())
                self.assertFalse(any(key in os.environ for key in runtime._LIBRARY_ENV))

    def test_uninstalled_explicit_staging_binding_is_preserved_and_partial_pair_rejected(self):
        uninstalled = Path(self.temporary.name)
        explicit = dict(zip(runtime._LIBRARY_ENV, (str(self.library), self.digest)))
        explicit["RH_NATIVE_INDEX_WRITER_ADMISSION"] = "staging-owned-admission"
        with patch.dict(os.environ, explicit):
            with runtime.release_native_environment(uninstalled):
                self.assertEqual(dict(os.environ), explicit)
            self.assertEqual(dict(os.environ), explicit)
        with patch.dict(os.environ, {"RH_NATIVE_INDEX_LIBRARY": str(self.library)}):
            with self.assertRaises(ValueError):
                with runtime.release_native_environment(uninstalled):
                    self.fail("partial runtime was admitted")

    def test_installed_selection_rejects_conflicting_runtime_and_any_staging_grant(self):
        cases = [{"RH_NATIVE_INDEX_LIBRARY": str(self.library)},
                 {"RH_NATIVE_INDEX_LIBRARY": str(self.library), "RH_NATIVE_INDEX_SHA256": "c" * 64}]
        cases += [{key: "not-an-installed-runtime-grant"} for key in runtime._ADMISSION_ENV]
        for environment in cases:
            with self.subTest(environment_keys=sorted(environment)), patch.dict(os.environ, environment, clear=True):
                with self.assertRaises(ValueError):
                    with runtime.release_native_environment(self.root):
                        self.fail("conflict was admitted")
                self.assertEqual(dict(os.environ), environment)

    def test_binding_rejects_wrong_release_path_shape_hash_and_unsealed_bytes(self):
        variants = [{**self.binding, "release_sha": "d" * 40},
                    {**self.binding, "library": "../other.so"},
                    {**self.binding, "library_sha256": "e" * 64},
                    {**self.binding, "unrecognized": True}]
        for value in variants:
            with self.subTest(value=value):
                self._write_binding(value)
                with self.assertRaises(ValueError):
                    with runtime.release_native_environment(self.root):
                        self.fail("bad binding was admitted")
        self._write_binding(self.binding)
        self.library.chmod(0o644)
        with self.assertRaises(ValueError):
            with runtime.release_native_environment(self.root):
                self.fail("mutable library was admitted")
        self.library.chmod(0o444)
        self.record.chmod(0o644)
        with self.assertRaises(ValueError):
            with runtime.release_native_environment(self.root):
                self.fail("mutable binding was admitted")

    def test_root_custody_failure_is_not_bypassed_or_leaked_into_environment(self):
        self.custody_mock.side_effect = ValueError("fixture root custody rejection")
        with self.assertRaisesRegex(ValueError, "root custody rejection"):
            with runtime.release_native_environment(self.root):
                self.fail("unsafe custody was admitted")
        self.assertEqual(dict(os.environ), {})


if __name__ == "__main__":
    unittest.main()
