from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from research_core import release_native_runtime as runtime
from research_core.json_support import canonical_json_bytes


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

    def test_cleared_host_observer_and_backup_cli_dispatch_receive_only_bound_runtime(self):
        for verb, owner in (("host-bridge", "_run_host_bridge"),
                            ("owner-create-asr0a-backup", "_run_owner_create_asr0a_backup"),
                            ("owner-inspect-asr0a-backup", "_run_owner_create_asr0a_backup")):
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
                patch.object(TOOL, "_run_owner_asr0a_preflight", side_effect=ValueError("fixture failure")), \
                patch.object(TOOL, "_emit"):
            self.assertEqual(TOOL.main(["owner-asr0a-preflight", "--request", "unused.json"]), 2)
            self.assertEqual({key: os.environ.get(key) for key in explicit}, explicit)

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
