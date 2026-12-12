"""Private subprocess of test_native_same_profile_save for an original v3 release.

Construct an authentic schema13 native introduction using the historical
release's own complete runtime, including its exact TEMP declarations. Only
the durable six-cut fixture and its published successor cross this boundary.
"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def introduce(root, directory):
    if (not sys.flags.isolated or os.geteuid() == 0 or not directory.is_absolute()
            or directory.resolve(strict=True) != directory or directory.stat().st_uid != os.getuid()
            or directory.stat().st_mode & 0o077 or not root.is_absolute() or root.resolve(strict=True) != root):
        raise ValueError("requires an isolated process and the test's private staging directory")
    core = root / "systems/mathematical_research/packages/research_core"
    sys.path[:0] = [str(core), str(core / "tests"), str(root), str(root / "systems/workstation_control/packages")]
    import schema13_incumbent_fixture as historical
    from research_core import release_native_runtime as runtime
    from research_core import schema13_index_placement as placement
    from research_core import schema13_index_snapshot as snapshot
    from research_core import schema13_index_transition as transition
    from test_schema13_index_transition import LIMITS

    if any(not Path(module.__file__).resolve(strict=True).is_relative_to(core)
           for module in (runtime, placement, snapshot, transition, historical)):
        raise ValueError("the introduction must use the original installed release")
    workspace = directory / historical.MISSION
    with runtime.release_native_environment(root), TemporaryDirectory(dir=directory) as scratch:
        historical.create_incumbent_source(workspace)
        frozen, shadow = Path(scratch) / "six-cuts", Path(scratch) / "index.sqlite3"
        receipt = snapshot.prepare_snapshot(workspace, historical.PROJECT, historical.MISSION, frozen)
        try:
            if receipt["project_commit"] != 6:
                raise ValueError("expected the original synthetic six-cut fixture")
            request = snapshot.prepare_request(frozen, Path(scratch) / "request-native.json",
                release_sha=root.name, native_sha256=os.environ["RH_NATIVE_INDEX_SHA256"], job_id="6" * 32)
            transition.catch_up(shadow, request=request, source_database=frozen / "workspace.sqlite3", limits=LIMITS)
            installed = placement.install(workspace, project_id=historical.PROJECT, mission_id=historical.MISSION,
                request=request, shadow_database=shadow, expected_database_identity=receipt["original_database_identity"],
                command_id="test.native-introduction", created_at="2026-11-22T00:00:00Z")
            if installed["project_commit"] != 7:
                raise ValueError("original native introduction did not publish a single successor")
        finally:
            frozen.chmod(0o700)


if __name__ == "__main__":
    introduce(Path(sys.argv[1]), Path(sys.argv[2]))
