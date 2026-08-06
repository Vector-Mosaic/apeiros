from __future__ import annotations

import inspect
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.workspace_paths import (  # noqa: E402
    PrincipalAttestation,
    WorkspacePathError,
    _issue_principal_attestation,
    _trusted_live_workspace_paths_from_base,
    attest_current_principal,
    default_workspace_root,
    resolve_trusted_live_workspace_paths,
    verify_principal_attestation,
)


class Card11PlatformPathTests(unittest.TestCase):
    def test_live_resolver_has_no_override_and_disposable_default_is_unchanged(self) -> None:
        self.assertEqual(tuple(inspect.signature(resolve_trusted_live_workspace_paths).parameters), ())
        with tempfile.TemporaryDirectory() as directory:
            disposable = default_workspace_root(
                platform_name="windows",
                environ={"LOCALAPPDATA": str(Path(directory) / "explicit")},
            )
            self.assertEqual(disposable.parts[-4:], (
                "VectorMosaic",
                "mathematical_research",
                "projects",
                "riemann_hypothesis",
            ))
            self.assertFalse(disposable.exists())

    def test_trusted_layout_binds_base_parent_root_and_control_without_creating(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            binding = _trusted_live_workspace_paths_from_base(base)
            self.assertEqual(
                binding.parent_relative_suffix,
                "VectorMosaic/mathematical_research/projects",
            )
            self.assertEqual(
                binding.root_relative_suffix,
                "VectorMosaic/mathematical_research/projects/riemann_hypothesis",
            )
            self.assertEqual(
                binding.workspace.root,
                base
                / "VectorMosaic"
                / "mathematical_research"
                / "projects"
                / "riemann_hypothesis",
            )
            self.assertIsNone(binding.direct_parent_identity)
            self.assertTrue(binding.root_observed_absent)
            self.assertEqual(
                binding.control.activation_lock,
                base
                / "VectorMosaic"
                / ".control"
                / "mathematical_research"
                / "riemann_hypothesis"
                / "activation.lock",
            )
            operation = binding.control.for_operation("card11.activate-001")
            self.assertEqual(operation.started.name, "started.json")
            self.assertEqual(operation.closeout.name, "closeout.json")
            self.assertFalse(binding.workspace.root.exists())
            self.assertFalse(binding.control.root.exists())

    def test_existing_direct_parent_is_identity_bound_and_unsafe_paths_fail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            parent = base / "VectorMosaic" / "mathematical_research" / "projects"
            parent.mkdir(parents=True)
            binding = _trusted_live_workspace_paths_from_base(base)
            self.assertIsNotNone(binding.direct_parent_identity)
            self.assertEqual(len(str(binding.direct_parent_identity)), 64)

            with patch(
                "research_core.workspace_paths._is_reparse_point",
                side_effect=lambda value: Path(value) == base,
            ):
                with self.assertRaisesRegex(
                    WorkspacePathError, "plain directory|symlink|reparse"
                ):
                    _trusted_live_workspace_paths_from_base(base)

    def test_existing_non_directory_component_fails_before_any_creation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            (base / "VectorMosaic").write_text("not a directory", encoding="utf-8")
            with self.assertRaisesRegex(WorkspacePathError, "non-plain directory"):
                _trusted_live_workspace_paths_from_base(base)

    def test_operation_id_cannot_escape_control_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            control = _trusted_live_workspace_paths_from_base(
                Path(directory).resolve()
            ).control
            for invalid in (
                "",
                "../escape",
                "nested/value",
                " value",
                "name.",
                "CON",
                "x" * 129,
            ):
                with self.subTest(operation_id=invalid):
                    with self.assertRaisesRegex(WorkspacePathError, "operation id"):
                        control.for_operation(invalid)

    def test_module_issued_attestation_is_sealed_and_process_bound(self) -> None:
        material = {
            "host_name": "TEST-HOST",
            "principal_name": "test-user",
            "principal_sid": "S-1-5-21-test",
            "session_id": 7,
            "process_id": os.getpid(),
        }
        attestation = _issue_principal_attestation(material)
        verify_principal_attestation(attestation)
        self.assertEqual(attestation.platform_family, "windows")
        self.assertEqual(len(attestation.sha256), 64)
        with self.assertRaises(TypeError):
            PrincipalAttestation(
                platform_family="windows",
                host_name="forged",
                principal_name="forged",
                principal_sid="S-1-forged",
                session_id=1,
                process_id=os.getpid(),
                issued_at="2026-08-06T00:00:00.000000Z",
                seal="0" * 64,
                issuer=object(),
            )

        object.__setattr__(attestation, "principal_name", "tampered")
        with self.assertRaisesRegex(WorkspacePathError, "seal"):
            verify_principal_attestation(attestation)

    @unittest.skipUnless(os.name == "nt", "real OS attestation requires Windows")
    def test_real_windows_attestation_and_known_folder_resolution(self) -> None:
        attestation = attest_current_principal()
        verify_principal_attestation(attestation)
        self.assertTrue(attestation.host_name)
        self.assertTrue(attestation.principal_name)
        self.assertTrue(attestation.principal_sid.startswith("S-"))
        self.assertGreaterEqual(attestation.session_id, 0)

        binding = resolve_trusted_live_workspace_paths()
        self.assertTrue(binding.known_folder_base.is_dir())
        self.assertEqual(len(binding.known_folder_base_identity), 64)
        self.assertEqual(binding.workspace.root.name, "riemann_hypothesis")


if __name__ == "__main__":
    unittest.main()
