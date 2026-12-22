#!/usr/bin/env python3
"""Build the native index, exercise Apeiros offline or initialize a local release.

Run from a clean source checkout as an unprivileged user. No command in this
tool starts a model. Cargo may fetch locked dependencies during build. The run
subcommand executes exactly the command you supply, with your normal privileges.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "systems/mathematical_research/packages/research_core"
CRATE = CORE / "native_index_engine"
BUILD = ROOT / ".apeiros-build"
CHECK = ROOT / "native/index-check.json"
PROJECT = "project.birch_swinnerton_dyer"
SUPPORTED_PROJECTS = {
    "project.birch_swinnerton_dyer": ".vector-mosaic-bsd-mission-model-projection.json",
    "project.collatz": ".vector-mosaic-collatz-mission-model-projection.json",
}
RELEASE = ROOT / ".vector-mosaic-rh-mission-release.json"
DISCOVERY = ROOT / "systems/mathematical_research/services/research-discovery/target/debug/rh-research-discovery"
sys.dont_write_bytecode = True
sys.path[:0] = [str(CORE), str(ROOT / "systems/workstation_control/packages"),
                str(ROOT / "scripts/tools"), str(ROOT / "tools")]

from research_core import native_store, release_native_runtime as runtime
from research_core.json_support import canonical_json_bytes, loads_strict_json_object


def require(value, explanation):
    if not value:
        raise ValueError(explanation)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checkout():
    """Require a real commit, including the operator's own local commits."""
    require((ROOT / ".git").exists(), "Use a Git checkout for Core. The arithmetic checker also works in a ZIP.")
    git = ["git", "--no-replace-objects", "-C", str(ROOT)]
    commit = subprocess.check_output([*git, "rev-parse", "--verify", "HEAD^{commit}"], text=True).strip()
    require(re.fullmatch("[0-9a-f]{40}", commit), "Core needs a full SHA-1 Git commit name.")
    changes = subprocess.check_output([*git, "status", "--porcelain=v1", "-uall"])
    require(not changes, "Uncommitted source files. Review git status and use a clean, trusted checkout.")
    return commit


def write(path, data, mode=0o444):
    path.parent.mkdir(parents=True, exist_ok=True)
    require(path.resolve() == path and not path.is_symlink(), f"Refusing redirected output {path}")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(data)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def build(offline):
    commit = checkout()
    require(shutil.which("cargo"), "Install Cargo and a Rust toolchain with edition 2024 support.")
    require(BUILD.resolve() == BUILD, "Build directory is a symlink.")
    command = ["cargo", "build", "--locked", "--release", "--manifest-path", str(CRATE / "Cargo.toml"),
               "--target-dir", str(BUILD / "cargo")]
    if offline:
        command.append("--offline")
    subprocess.run(command, check=True, cwd=CRATE, stdout=sys.stderr)
    product = BUILD / "cargo/release" / Path(runtime.LIBRARY_NAME).name
    library = BUILD / product.name
    write(library, product.read_bytes())
    digest = sha256(library)
    native_store.admitted_library(binding=(str(library), digest))
    require(checkout() == commit, "Checkout changed while building the native library.")
    receipt = {"schema": "apeiros.local-index-build.v1", "source_commit": commit,
               "native_sha256": digest, "rustc": subprocess.check_output(["rustc", "-V"], text=True).strip()}
    write(BUILD / "build.json", canonical_json_bytes(receipt))
    return receipt


def local_runtime():
    commit = checkout()
    receipt = BUILD / "build.json"
    require(receipt.is_file(), "Build first with python3 tools/apeiros.py build")
    value = loads_strict_json_object(receipt.read_bytes())
    require(value.get("schema") == "apeiros.local-index-build.v1" and value.get("source_commit") == commit,
            "The native build belongs to another checkout. Run the build command again.")
    library = BUILD / Path(runtime.LIBRARY_NAME).name
    digest = value["native_sha256"]
    native_store.admitted_library(binding=(str(library), digest))
    for key in tuple(os.environ):
        if key.startswith(("RH_NATIVE_INDEX_", "RHX_FROZEN_ORDINARY_OWNER_SET_")):
            del os.environ[key]
    os.environ.update(RH_NATIVE_INDEX_LIBRARY=str(library), RH_NATIVE_INDEX_SHA256=digest)
    return commit, library, digest


def offline_demo(commit, discovery=False):
    from demonstrate import run
    if discovery:
        require(DISCOVERY.is_file(), "Build the optional Discovery debug executable first. See docs/reproducing.md.")
    return run(commit, discovery=DISCOVERY if discovery else None)


def prepare_host():
    """Generate only local runtime records. The administrator seals a separate install."""
    from research_core.mission_operation_contract import project_mission_host_model_projection
    from research_core.research_model import deep_thaw
    import rh_mission

    commit, source, digest = local_runtime()
    report = offline_demo(commit)
    require(report["native_index"]["native_sha256"] == digest, "Demo loaded a different native index.")
    require(sha256(source) == digest and checkout() == commit, "Checkout changed during the demo.")
    check = {"schema": "apeiros.local-index-check.v1", "source_commit": commit,
             "native_sha256": digest, "arithmetic_sha256": report["arithmetic_sha256"],
             "checks": [step["event"] for step in report["steps"]], "status": report["status"]}
    # A binding in the checkout root would mark a writable development
    # checkout as an installed release. Install markers only during assembly.
    prepared = BUILD / "host"
    library = prepared / runtime.LIBRARY_NAME
    check_path = prepared / CHECK.relative_to(ROOT)
    release_path = prepared / RELEASE.name
    binding_path = prepared / runtime.BINDING_NAME
    write(library, source.read_bytes())
    native_store.admitted_library(binding=(str(library), digest))
    write(check_path, canonical_json_bytes(check))
    binding = {"schema": runtime.SCHEMA, "release_sha": commit, "library": runtime.LIBRARY_NAME,
               "library_sha256": digest, "qualification_sha256": sha256(check_path)}
    write(binding_path, canonical_json_bytes(binding))
    projections = []
    for project_id, filename in SUPPORTED_PROJECTS.items():
        projection_path = prepared / filename
        write(projection_path, canonical_json_bytes(deep_thaw(project_mission_host_model_projection(project_id=project_id))))
        projections.append(projection_path)
    write(release_path, canonical_json_bytes({
        "schema_version": rh_mission.MISSION_RELEASE_RECORD_SCHEMA_VERSION, "release_sha": commit,
    }))
    return {"status": "prepared", "source_commit": commit, "native_sha256": digest,
            "files": [str(p.relative_to(ROOT)) for p in (library, check_path, binding_path, *projections, release_path)],
            "scope": "Local Core check and runtime records. Follow the Host guide to install and preflight."}


def installed_selection(project_id=PROJECT):
    """Reuse both owners' checks before any Store effect or provider action."""
    from research_core.mission_operation_contract import project_mission_host_model_projection
    from research_core.mission_owner import successor_mission_contract
    from research_core.research_model import deep_thaw
    import rh_mission

    require(project_id in SUPPORTED_PROJECTS, f"Unsupported project {project_id!r}")
    projection = ROOT / SUPPORTED_PROJECTS[project_id]
    require(not (ROOT / ".git").exists() and re.fullmatch("[0-9a-f]{40}", ROOT.name),
            "init requires a sealed installed release. See the Host guide.")
    require(rh_mission._read_owner_release_commit() == ROOT.name, "Installed release identity differs.")
    for path in (RELEASE, projection, CHECK, ROOT / runtime.BINDING_NAME):
        require(path.is_file(), f"Missing {path.name}. Follow the Host guide.")
        native_store._admission_custody(path, kind="installed release")
        stat = path.stat()
        require(stat.st_nlink == 1 and not stat.st_mode & 0o222, f"Unsealed file {path.name}")
    with runtime.release_native_environment(ROOT):
        binding = loads_strict_json_object((ROOT / runtime.BINDING_NAME).read_bytes())
        check = loads_strict_json_object(CHECK.read_bytes())
        require(sha256(CHECK) == binding["qualification_sha256"] and check["status"] == "passed"
                and check["schema"] == "apeiros.local-index-check.v1" and check["source_commit"] == ROOT.name
                and check["native_sha256"] == binding["library_sha256"], "Native check record does not match.")
        expected = deep_thaw(project_mission_host_model_projection(project_id=project_id))
        require(canonical_json_bytes(expected) == projection.read_bytes(), "Mission tools differ from Core.")
        profile = rh_mission._read_owner_model_profile()["profile"]
        require(profile.get("provider", "openai") == "openai" and "peer_runtime" not in profile,
                "This operator guide covers a single locally authorized Codex runtime.")
        require(profile.get("reasoning_effort") == "persistent"
                and profile.get("helper_reasoning_effort", profile.get("reasoning_effort")) == "persistent",
                "Apeiros v1.0.0 requires Persistent reasoning for participants and helpers.")
        selection = {"provider": "openai", "model": profile["model"],
                     "reasoning_effort": profile["reasoning_effort"],
                     "helper_reasoning_effort": profile.get("helper_reasoning_effort", profile["reasoning_effort"]),
                     "role1_collaboration": {"mode": "solo"}}
        successor_mission_contract(project_id=project_id, execution_policy_selection=selection)
    return selection


def init(workspace, dry_run, resume, project_id=PROJECT):
    import rh_mission
    from research_core.mission_preparation import CHARTER_MISSIONS
    from research_core.workspace_paths import WorkspacePaths
    from research_core.workspace_store import WorkspaceStore

    selection = installed_selection(project_id)
    mission_id = CHARTER_MISSIONS[project_id]
    paths = WorkspacePaths.from_root(workspace)
    require(workspace.is_absolute() and paths.root == workspace and workspace.resolve() == workspace,
            "Select a canonical absolute path without symlinks.")
    parent = workspace.parent.stat()
    require(parent.st_uid == os.getuid() and not parent.st_mode & 0o077,
            "The workspace parent must be a private directory owned by this user (mode 0700).")
    require(not any((p / "workspace.sqlite3").exists() for p in workspace.parents),
            "Do not nest workspaces.")
    opening_commit = 0
    if workspace.exists():
        require(resume, "That workspace exists. Use --resume only for this interrupted opening.")
        require(workspace.stat().st_uid == os.getuid() and not workspace.stat().st_mode & 0o077,
                "Existing workspace ownership or mode differs.")
        with runtime.release_native_environment(ROOT):
            metadata = WorkspaceStore.open(paths, expected_project_id=project_id).read_metadata()
        opening_commit = metadata["current_project_commit"]
        allowed = {(1, "active", 1), (1, "quiesced", None), (2, "quiesced", None)}
        require((opening_commit, metadata["lifecycle"], metadata["current_writer_epoch"]) in allowed,
                "This is not an interrupted opening or a stopped initial workspace.")
    elif resume:
        raise ValueError("No interrupted opening found. Choose the original workspace.")
    result = {"workspace": str(workspace), "source_commit": ROOT.name,
              "project_id": project_id, "mission_id": mission_id, "selection": selection}
    if dry_run:
        return {"status": "ready_for_initialization", "observed_project_commit": opening_commit, **result}
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix=".opening-", dir=workspace.parent) as folder:
        common = {"workspace_root": str(workspace), "mission_id": mission_id,
                  "source_commit": ROOT.name, "execution_policy_selection": selection}
        request = Path(folder) / "request.json"
        for verb, data in (
            ("owner-genesis", {"schema_version": rh_mission.MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION, **common}),
            ("owner-initialize-scientific-context", {
                "schema_version": "mathematical_research.fresh_opening_science_request.v1", "project_id": project_id, **common,
            }),
        ):
            if verb == "owner-genesis" and opening_commit:
                # The opening-science owner checks the existing genesis and
                # Context against this commit and execution policy. It can
                # release only the original writer after interrupted genesis.
                continue
            write(request, canonical_json_bytes(data))
            command = [sys.executable, "-IB", str(ROOT / "scripts/tools/rh_mission.py"), verb,
                       "--project-id", project_id, "--mission-id", mission_id,
                       "--workspace-root", str(workspace), "--request", str(request), "--format", "json"]
            operation = subprocess.run(command, capture_output=True)
            if operation.returncode:
                reply = loads_strict_json_object(operation.stdout) if operation.stdout else {}
                raise RuntimeError(f"{verb} failed. Preserve the workspace and inspect the opening. "
                                   f"{reply.get('errors', 'No Core response.')}")
            if verb == "owner-genesis" and opening_commit == 0:
                # Bind the directory just created by the owner. An object
                # made before its creation correctly treats its inode as new.
                paths = WorkspacePaths.from_root(workspace)
            paths.revalidate_physical(require_root=True, require_database=True)
    with runtime.release_native_environment(ROOT):
        metadata = WorkspaceStore.open(paths, expected_project_id=project_id).read_metadata()
        require((metadata["current_project_commit"], metadata["lifecycle"], metadata["current_writer_epoch"])
                == (2, "quiesced", None), "The initial Store did not reach the stopped opening.")
    return {"status": "initialized", **result, "project_commit": 2, "lifecycle": "quiesced"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="write the report as JSON")
    sub = parser.add_subparsers(dest="action", required=True)
    comp = sub.add_parser("build", help="compile the locked native library for this checkout")
    comp.add_argument("--offline", action="store_true", help="use only locally cached Cargo dependencies")
    demo = sub.add_parser("demo", help="check the arithmetic and replay a scripted research investigation")
    demo.add_argument("--discovery", action="store_true", help="feed a local index and check source recovery")
    run = sub.add_parser("run", help="run your own command with the explicit native library binding")
    run.add_argument("command", nargs=argparse.REMAINDER)
    sub.add_parser("prepare-host", help="run the offline demo and create local release inputs")
    installation = sub.add_parser("init", help="open one independent BSD or Collatz workspace from the installed release")
    installation.add_argument("--workspace", type=Path, required=True)
    installation.add_argument("--project", choices=tuple(SUPPORTED_PROJECTS), default=PROJECT,
                              help="project charter to initialize (default: project.birch_swinnerton_dyer)")
    installation.add_argument("--dry-run", action="store_true", help="preflight installation and paths only")
    installation.add_argument("--resume", action="store_true", help="replay the same interrupted initial opening")
    args = parser.parse_args()
    try:
        require(sys.platform == "linux" and platform.machine() == "x86_64" and sys.version_info >= (3, 12),
                "Core quickstart requires Linux x86_64 and Python 3.12 or newer.")
        require(os.geteuid() != 0, "Use an unprivileged account.")
        if args.action == "build":
            result = build(args.offline)
        elif args.action == "prepare-host":
            result = prepare_host()
        elif args.action == "init":
            result = init(args.workspace, args.dry_run, args.resume, project_id=args.project)
        elif args.action == "run":
            command = args.command[1:] if args.command[:1] == ["--"] else args.command
            if not command or args.json:
                parser.error("run needs a command after -- and passes its output through directly")
            local_runtime()
            os.execvp(command[0], command)
        else:
            commit, _, _ = local_runtime()
            result = offline_demo(commit, discovery=args.discovery)
        if args.action == "demo" and not args.json:
            print("Apeiros  /  offline review of equal sums of cubes")
            for step in result["steps"]:
                print(f'{step["project_commit"]:>3}  {step["event"]}')
                for field in ("statement", "finding", "handle"):
                    if field in step:
                        print("     " + step[field])
            print("\nPassed. " + result["limits"])
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}))
        else:
            print(f"apeiros: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
