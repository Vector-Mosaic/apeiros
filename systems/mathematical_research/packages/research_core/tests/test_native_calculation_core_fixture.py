"""Prepare/release the real isolated Core used by the managed-native fixture.

Only the fixed historical input construction is a fixture. Organization control
and native identity binding go through the installed Host's PythonMissionBridge.
The caller retains this original Store and native calculation results.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import unittest

RELEASE_ROOT = Path(__file__).resolve().parents[5]
for root in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent,
             RELEASE_ROOT / "systems/workstation_control/packages"):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from research_core.mission_attempt_runtime import installed_release_source_digest
from research_core.workspace_paths import WorkspacePaths, attest_current_principal
from research_core.workspace_store import WorkspaceStore
from test_workspace_organization_store import organization_store_fixture


def prepare(output_root: Path, source_commit: str) -> dict:
    installed_release_source_digest(RELEASE_ROOT, source_commit)
    if (not output_root.is_absolute() or output_root != output_root.resolve(strict=True)
            or not output_root.is_dir() or any(output_root.iterdir())):
        raise ValueError("output_root must be an existing empty exact absolute directory")
    check = unittest.TestCase()
    state = output_root / "state"
    state.mkdir()
    try:
        h = organization_store_fixture(check, quiesced=True,
            commissioning_parent=state, commissioning_source_commit=source_commit)
        check.assertEqual(h.store.read_metadata()["schema_version"], 13)
        check.assertEqual(h.store.read_metadata()["lifecycle"], "quiesced")
        report = {"source_commit": source_commit, "workspace_root": str(h.store.paths.root),
                  "project_id": h.store.project_id, "mission_id": h.mission_id}
    finally:
        check.assertTrue(check.doCleanups(), "fixture preparation cleanup failed")
    (output_root / "core-fixture.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def quiesce(output_root: Path, source_commit: str) -> dict:
    installed_release_source_digest(RELEASE_ROOT, source_commit)
    report = json.loads((output_root / "core-fixture.json").read_text(encoding="utf-8"))
    if report["source_commit"] != source_commit:
        raise ValueError("fixture release identity changed")
    expected = (output_root / "state/workspace").resolve(strict=True)
    if Path(report["workspace_root"]) != expected:
        raise ValueError("fixture Store is not the exact task-owned retained root")
    paths = WorkspacePaths.from_root(expected)
    store = WorkspaceStore.open(paths)
    metadata = store.read_metadata()
    if metadata["current_writer_epoch"] is not None:
        lease = store.reissue_writer_lease(attest_current_principal())
        store.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
    metadata = WorkspaceStore.open(paths).read_metadata()
    if metadata["lifecycle"] != "quiesced":
        raise AssertionError("fixture writer was not released")
    report["final_lifecycle"] = metadata["lifecycle"]
    report["final_project_commit"] = metadata["current_project_commit"]
    (output_root / "core-release.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "quiesce"))
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    args = parser.parse_args()
    print(json.dumps((prepare if args.action == "prepare" else quiesce)(args.output_root, args.source_commit)))
