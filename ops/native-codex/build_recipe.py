"""Reproduce the pinned Codex dependency for Linux x86_64.

Prefer a verified existing runtime over compiling this unchanged dependency.
This optional source recipe uses an explicit, isolated workspace; it never
installs globally, changes running services or imports an existing Codex home.
"""

from __future__ import annotations

import argparse
import base64
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import tomllib
import urllib.request


UPSTREAM_URL = "https://github.com/openai/codex.git"
UPSTREAM_COMMIT = "3d2ee51ca2d5db578f328aa75e20aa22c0197c9a"
UPSTREAM_VERSION = "0.153.4"
RUST_TOOLCHAIN = "1.95.0"
TARGET = "x86_64-unknown-linux-gnu"
PATCH_ID = "rh-fresh-worker-dynamic-tools-v1"
PATCH_NAME = "inherit_dynamic_tools.patch"
UPSTREAM_LOCK_SHA256 = "3494b8a78d0f643556a83a9cc184e912bcab9f4c5640288952f4223452ba5dc8"
EFFECTIVE_LOCK_SHA256 = "a2cb91dfb2e8112bc81d05158fa00b9698e2df8cc1ae0547b5dc5606a44904d3"
WORKSPACE_PACKAGE_COUNT = 149
REGRESSION = "fresh_child_helper_dynamic_tool_inheritance"
REGRESSION_FILE = "verify_dynamic_tool_inheritance.py"
BINARY_NAMES = ("codex", "codex-code-mode-host")
COMPANION_URL = "https://registry.npmjs.org/@openai/codex/-/codex-0.153.4-linux-x64.tgz"
COMPANION_INTEGRITY = "sha512-x1EcwBlY3AObM1VTUHNM2AzAJQsyreGdagpF+qFiYi/Oa30VBktvvG0C6tLtCzqW6hjZNWkGZQWmeVk7MuJKWg=="
COMPANION_MEMBER = "package/vendor/x86_64-unknown-linux-musl/bin/codex-code-mode-host"
BUILD_ENV = {
    "CARGO_BUILD_JOBS": "1",
    "CARGO_INCREMENTAL": "0",
    "CARGO_NET_GIT_FETCH_WITH_CLI": "true",
    "CARGO_PROFILE_RELEASE_DEBUG": "0",
    "CARGO_PROFILE_RELEASE_STRIP": "symbols",
    "RUSTFLAGS": "-C link-arg=-fuse-ld=lld",
    "RUST_BACKTRACE": "1",
}
BUILD_COMMAND = [
    "cargo", "build", "--locked", "--offline", "--release", "--target", TARGET,
    "-p", "codex-cli", "--bin", "codex",
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def describe() -> dict:
    return {
        "schema": "rh-native-codex-build.v1",
        "upstream_url": UPSTREAM_URL,
        "upstream_commit": UPSTREAM_COMMIT,
        "upstream_version": UPSTREAM_VERSION,
        "patch_id": PATCH_ID,
        "patch_file": PATCH_NAME,
        "lock_normalization": {
            "kind": "pinned-upstream-workspace-release-version",
            "upstream_sha256": UPSTREAM_LOCK_SHA256,
            "effective_sha256": EFFECTIVE_LOCK_SHA256,
            "local_package_count": WORKSPACE_PACKAGE_COUNT,
            "from_version": "0.0.0",
            "to_version": UPSTREAM_VERSION,
        },
        "rust_toolchain": RUST_TOOLCHAIN,
        "target": TARGET,
        "profile": "release",
        "build_environment": BUILD_ENV,
        "build_command": BUILD_COMMAND,
        "regression_recipe": {
            "name": REGRESSION,
            "file": REGRESSION_FILE,
            "execution": "Python black-box check against the exact newly built CLI; local mock only",
        },
        "binary_names": list(BINARY_NAMES),
        "companion_origin": {
            "package": "@openai/codex@0.153.4-linux-x64",
            "url": COMPANION_URL,
            "integrity": COMPANION_INTEGRITY,
            "member": COMPANION_MEMBER,
        },
        "effects": "Selected Linux workspace: fetch fixed dependencies, build offline, check local mock, assemble",
        "does_not": "deploy, install globally, use production accounts, invoke a model, run full suites",
    }


def run(command: list[str], cwd: Path, env: dict[str, str], log_path: Path) -> str:
    """Retain the real exit code and stream output; no elapsed-work timeout."""
    rendered = subprocess.list2cmdline(command)
    print(f"+ {rendered}", flush=True)
    chunks: deque[str] = deque(maxlen=4096)
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"\n+ {rendered}\n")
        log.flush()
        with subprocess.Popen(
            command, cwd=cwd, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            start_new_session=True,
        ) as process:
            previous_handlers = {}
            stopped = []
            def request_stop(signum, _frame):
                stopped.append(signum)
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGINT)
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous_handlers[signum] = signal.signal(signum, request_stop)
            try:
                assert process.stdout is not None
                for line in process.stdout:
                    log.write(line)
                    log.flush()
                    chunks.append(line)
                return_code = process.wait()
            finally:
                for signum, handler in previous_handlers.items():
                    signal.signal(signum, handler)
            if stopped:
                raise InterruptedError("Stopped on signal; completed Cargo outputs remain in the workspace")
        if return_code:
            # Inputs are the fixed public upstream and credential-free
            # source. Retain enough compiler failure context in the bounded
            # control output before the owning scratch is cleaned.
            print("Native command failed; diagnostic tail:\n" + "".join(chunks)[-8192:], file=sys.stderr, flush=True)
            raise subprocess.CalledProcessError(return_code, command)
    return "".join(chunks)


def copy_official_companion(work: Path, native: Path) -> None:
    """Obtain the unchanged, integrity-pinned official companion."""
    archive_path = work / "codex-0.153.4-linux-x64.tgz"
    with urllib.request.urlopen(COMPANION_URL) as response, archive_path.open("xb") as output:
        shutil.copyfileobj(response, output)
    digest = hashlib.sha512()
    with archive_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    integrity = "sha512-" + base64.b64encode(digest.digest()).decode("ascii")
    if integrity != COMPANION_INTEGRITY:
        raise RuntimeError("Official native companion package failed its pinned integrity check")
    with tarfile.open(archive_path, "r:gz") as archive:
        member = archive.getmember(COMPANION_MEMBER)
        if not member.isfile():
            raise RuntimeError("Official companion is not the expected regular file")
        stream = archive.extractfile(member)
        if stream is None:
            raise RuntimeError("Official companion bytes are missing")
        with stream, (native / "codex-code-mode-host").open("xb") as output:
            shutil.copyfileobj(stream, output)
    (native / "codex-code-mode-host").chmod(0o755)


def normalized_workspace_lock(raw: bytes) -> bytes:
    """Correct only this release's stale local package versions, never resolve deps.

    Upstream's release commit changed just workspace.package.version. Its 149
    source-less path packages all inherit that version, but Cargo.lock still
    says 0.0.0. No local references are version-qualified in this exact lock.
    Fixed input/output hashes bind the complete reviewed correction, including
    all external source/version/checksum rows that must remain untouched.
    """
    if hashlib.sha256(raw).hexdigest() != UPSTREAM_LOCK_SHA256:
        raise RuntimeError("Upstream lockfile differs from the reviewed release-version correction")
    text = raw.decode("utf-8")
    packages = tomllib.loads(text)["package"]
    local_names = {
        package["name"] for package in packages
        if "source" not in package and package["version"] == "0.0.0"
    }
    if len(local_names) != WORKSPACE_PACKAGE_COUNT:
        raise RuntimeError("The pinned local package identities differ from the reviewed correction")
    parts = re.split(r"(?m)(?=^\[\[package\]\]$)", text)
    changed = 0
    for index, part in enumerate(parts):
        if not part.startswith("[[package]]"):
            continue
        package = tomllib.loads(part)["package"][0]
        if package["name"] in local_names and "source" not in package:
            parts[index], count = re.subn(
                r'^version = "0\.0\.0"$', f'version = "{UPSTREAM_VERSION}"',
                part, count=1, flags=re.MULTILINE,
            )
            changed += count
    normalized = "".join(parts).encode("utf-8")
    if changed != WORKSPACE_PACKAGE_COUNT or hashlib.sha256(normalized).hexdigest() != EFFECTIVE_LOCK_SHA256:
        raise RuntimeError("Internal release-version correction did not match the reviewed effective lock")
    return normalized


def build_context(source_ref: str, work_root: Path) -> tuple[Path, dict[str, str]]:
    """Use the operator-selected authenticated archive and build workspace.

    source_ref identifies this repository's selected commit. The directory is
    dedicated to this build and carries no research data or account credentials.
    """
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("Native execution is supported on Linux x86_64 only")
    if re.fullmatch(r"[0-9a-f]{40}", source_ref) is None:
        raise ValueError("source-ref must identify the exact selected repository commit")
    work = work_root.absolute()
    if work.is_symlink() or not work.is_dir() or work.resolve(strict=True) != work:
        raise ValueError("The native workspace must be an existing ordinary directory")
    home = work / "home"
    home.mkdir(exist_ok=True)
    if home.is_symlink() or not home.is_dir() or home.resolve(strict=True) != home:
        raise ValueError("The native build home must be an ordinary scratch directory")
    base_env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR") if key in os.environ}
    env = {**base_env, **BUILD_ENV, "HOME": str(home), "CARGO_TARGET_DIR": str(work / "target"),
           "CARGO_HOME": str(work / "cargo"), "RUSTUP_HOME": str(work / "rustup")}
    return work, env


def save_receipt(work: Path, receipt: dict) -> None:
    (work / "result.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


def load_receipt(work: Path, source_ref: str, *, expected_status: str) -> dict:
    receipt = json.loads((work / "result.json").read_text(encoding="utf-8"))
    patch = Path(__file__).resolve().with_name(PATCH_NAME)
    if (not isinstance(receipt, dict) or receipt.get("source_ref") != source_ref
            or receipt.get("status") != expected_status
            or any(receipt.get(key) != value for key, value in describe().items())
            or receipt.get("patch_sha256") != sha256(patch)):
        raise ValueError("Native preparation does not match this exact source and phase")
    return receipt


def prepare_dependencies(work: Path, env: dict[str, str], receipt: dict) -> None:
    """Network-enabled fixed dependency preparation; no compiler or model call."""
    upstream = work / "upstream"
    upstream.mkdir()
    native = work / "native"
    native.mkdir()
    log_path = work / "build.log"
    patch = Path(__file__).resolve().with_name(PATCH_NAME)
    try:
        run(["git", "init", "--quiet"], upstream, env, log_path)
        run(["git", "remote", "add", "origin", UPSTREAM_URL], upstream, env, log_path)
        run(["git", "fetch", "--depth", "1", "origin", UPSTREAM_COMMIT], upstream, env, log_path)
        run(["git", "checkout", "--detach", "FETCH_HEAD"], upstream, env, log_path)
        checked_out = run(["git", "rev-parse", "HEAD"], upstream, env, log_path).strip()
        if checked_out != UPSTREAM_COMMIT:
            raise RuntimeError("Upstream checkout does not match the fixed source commit")
        rust_root = upstream / "codex-rs"
        toolchain_file = rust_root / "rust-toolchain.toml"
        toolchain = tomllib.loads(toolchain_file.read_text(encoding="utf-8"))
        if toolchain["toolchain"]["channel"] != RUST_TOOLCHAIN:
            raise RuntimeError("Upstream Rust toolchain differs from the reviewed recipe")
        lockfile = rust_root / "Cargo.lock"
        receipt["upstream_cargo_lock_sha256"] = sha256(lockfile)
        receipt["rust_toolchain_file_sha256"] = sha256(toolchain_file)
        run(["git", "apply", "--check", str(patch)], upstream, env, log_path)
        run(["git", "apply", str(patch)], upstream, env, log_path)
        if sha256(lockfile) != receipt["upstream_cargo_lock_sha256"]:
            raise RuntimeError("The inheritance patch must not alter upstream Cargo.lock")
        workspace = tomllib.loads((rust_root / "Cargo.toml").read_text(encoding="utf-8"))
        if workspace["workspace"]["package"]["version"] != UPSTREAM_VERSION:
            raise RuntimeError("The pinned upstream workspace release version changed")
        lockfile.write_bytes(normalized_workspace_lock(lockfile.read_bytes()))
        receipt["cargo_lock_sha256"] = sha256(lockfile)
        receipt["effective_cargo_lock_sha256"] = receipt["cargo_lock_sha256"]
        save_receipt(work, receipt)
        copy_official_companion(work, native)
        # The operator supplies rustup; this operation installs only its private
        # pinned toolchain in the selected build workspace.
        run(["rustup", "toolchain", "install", RUST_TOOLCHAIN, "--profile", "minimal", "--no-self-update"],
            upstream, env, log_path)
        run(["rustup", "target", "add", "--toolchain", RUST_TOOLCHAIN, TARGET], upstream, env, log_path)
        for command in ("rustc", "cargo"):
            receipt[f"{command}_version"] = run(
                ["rustup", "run", RUST_TOOLCHAIN, command, "--version"], rust_root, env, log_path).strip()
        run(["rustup", "run", RUST_TOOLCHAIN, "cargo", "fetch", "--locked", "--target", TARGET],
            rust_root, env, log_path)
        if sha256(lockfile) != receipt["cargo_lock_sha256"]:
            raise RuntimeError("Dependency fetch changed the pinned lockfile")
        receipt["status"] = "dependencies_prepared"
    finally:
        save_receipt(work, receipt)


def build(work: Path, env: dict[str, str], receipt: dict) -> None:
    """Compile from the prepared closure with Cargo's locked/offline selection."""
    rust_root = work / "upstream/codex-rs"
    if sha256(rust_root / "Cargo.lock") != EFFECTIVE_LOCK_SHA256:
        raise ValueError("Prepared native lockfile changed")
    run(["rustup", "run", RUST_TOOLCHAIN, *BUILD_COMMAND], rust_root, env, work / "build.log")
    if sha256(rust_root / "Cargo.lock") != EFFECTIVE_LOCK_SHA256:
        raise ValueError("Native compilation changed the pinned lockfile")
    native = work / "native"
    shutil.copy2(work / "target" / TARGET / "release" / "codex", native / "codex")
    (native / "codex").chmod(0o755)
    receipt.update(status="built", build_passed=True)


def check(work: Path, env: dict[str, str], receipt: dict, runtime_destination: Path) -> None:
    """Actual CLI child/helper proof on private loopback, then runtime assembly."""
    native = work / "native"
    log_path = work / "build.log"
    regression_file = Path(__file__).resolve().with_name(REGRESSION_FILE)
    regression_result = work / "native-regression.json"
    run([sys.executable, str(regression_file), "--codex", str(native / "codex"),
         "--result", str(regression_result)], work, env, log_path)
    native_result = json.loads(regression_result.read_text(encoding="utf-8"))
    expected = {"status": "passed", "name": REGRESSION, "passed": 1, "failed": 0, "ignored": 0}
    if any(native_result.get(key) != value for key, value in expected.items()):
        raise RuntimeError("Focused native regression did not report its actual passing execution")
    receipt["regression"] = {"name": REGRESSION, "passed": 1, "failed": 0, "ignored": 0}
    receipt["regression_result_sha256"] = sha256(regression_result)
    receipt["regression_file_sha256"] = sha256(regression_file)
    receipt["binaries"] = {
        name: {"sha256": sha256(native / name), "size_bytes": (native / name).stat().st_size,
               "origin": "patched-source-build" if name == "codex" else "official-npm-platform"}
        for name in BINARY_NAMES
    }
    receipt["version_output"] = run([str(native / "codex"), "--version"], native, env, log_path).strip()
    if receipt["version_output"] != f"codex-cli {UPSTREAM_VERSION}":
        raise RuntimeError("Built CLI reports an unexpected upstream version")
    receipt["elf_dependencies"] = run(["ldd", str(native / "codex")], native, env, log_path)
    for name in ("LICENSE", "NOTICE"):
        shutil.copy2(work / "upstream" / name, native / name)
    receipt["license_files"] = {name: sha256(native / name) for name in ("LICENSE", "NOTICE")}
    receipt.update(status="passed", finished_at_unix=time.time())
    (native / "runtime-identity.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    from install_runtime import install_runtime
    install_runtime(native, runtime_destination)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--describe", action="store_true", help="Print the fixed recipe without network or build effects")
    mode.add_argument("--prepare-dependencies", action="store_true", help="Fetch the fixed dependency closure; no compilation")
    mode.add_argument("--build", action="store_true", help="Compile offline from prepared dependencies")
    mode.add_argument("--check", action="store_true", help="Exercise child/helper delivery with a local mock and assemble")
    parser.add_argument("--source-ref", help="Exact selected repository commit SHA")
    parser.add_argument("--work-root", type=Path, help="Existing dedicated build directory")
    parser.add_argument("--runtime-destination", type=Path, help="Check only: empty ordinary runtime output directory")
    parser.add_argument("--resume-build", action="store_true", help="With --build: explicitly resume an interrupted/failed compilation")
    args = parser.parse_args(argv)
    if args.describe:
        if args.source_ref or args.work_root or args.runtime_destination or args.resume_build:
            parser.error("--describe has no execution inputs")
        print(json.dumps(describe(), indent=2))
        return 0
    if not args.source_ref or not args.work_root:
        parser.error("Execution requires --source-ref and --work-root")
    if args.check != bool(args.runtime_destination):
        parser.error("--runtime-destination is required only with --check")
    if args.resume_build and not args.build:
        parser.error("--resume-build is only valid with --build")
    work, env = build_context(args.source_ref, args.work_root)
    # Prevent two invocations from modifying one source/dependency/target tree.
    import fcntl
    lock = (work / "operation.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if args.prepare_dependencies:
        if (work / "result.json").exists():
            raise ValueError("Native preparation already exists; reconcile it rather than repeat it")
        receipt = {**describe(), "source_ref": args.source_ref,
                   "patch_sha256": sha256(Path(__file__).resolve().with_name(PATCH_NAME)),
                   "status": "preparing_dependencies", "started_at_unix": time.time()}
    else:
        status = "built" if args.check else "dependencies_prepared"
        if args.resume_build:
            prior = json.loads((work / "result.json").read_text(encoding="utf-8"))
            if prior.get("status") not in ("interrupted", "failed") or prior.get("phase") != "build":
                raise ValueError("Only a failed/interrupted build may resume; inspect result.json")
            status = prior["status"]
        receipt = load_receipt(work, args.source_ref, expected_status=status)
    receipt["phase"] = "prepare" if args.prepare_dependencies else "build" if args.build else "check"
    for stale in ("error", "failed_command", "command_return_code", "finished_at_unix"):
        receipt.pop(stale, None)
    save_receipt(work, receipt)
    try:
        if args.prepare_dependencies:
            prepare_dependencies(work, env, receipt)
        elif args.build:
            build(work, env, receipt)
        else:
            check(work, env, receipt, args.runtime_destination)
    except Exception as error:
        receipt.update(status="interrupted" if isinstance(error, InterruptedError) else "failed",
                       error=str(error), finished_at_unix=time.time())
        if isinstance(error, subprocess.CalledProcessError):
            receipt.update(failed_command=error.cmd, command_return_code=error.returncode)
        raise
    finally:
        save_receipt(work, receipt)
    print(json.dumps({"status": receipt["status"], "source_ref": args.source_ref}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
