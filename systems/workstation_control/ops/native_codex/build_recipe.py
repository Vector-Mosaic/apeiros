"""Build the fixed Apeiros Codex dependency and qualify it against loopback fixtures."""

from __future__ import annotations

import argparse
import base64
import codecs
from collections import deque
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
import tomllib
import urllib.request


UPSTREAM_URL = "https://github.com/openai/codex.git"
UPSTREAM_COMMIT = "50c90d2e9294930c2a5ee77eb106498f1e2a096e"
UPSTREAM_VERSION = "0.177.4"
RUST_TOOLCHAIN = "1.99.1"
TARGET = "x86_64-unknown-linux-gnu"
PATCH_ID = "rh-fresh-worker-dynamic-tools-v1"
PATCH_NAME = "inherit_dynamic_tools.patch"
MANAGED_PATCH_ID = "rh-managed-participant-control-v1"
MANAGED_PATCH_NAME = "managed_participant_control.patch"
ULTRA_PATCH_ID = "rh-ultra-effort-fail-closed-v1"
ULTRA_PATCH_NAME = "ultra_effort_fail_closed.patch"
HELPER_PATCH_ID = "rh_native_helper_family_custody_v1"
HELPER_PATCH_NAME = "native_helper_lifecycle.patch"
RUNTIME_POLICY_PATCH_ID = "rh-managed-runtime-policy-input-v1"
RUNTIME_POLICY_PATCH_NAME = "runtime_policy_input.patch"
OVERLOAD_PATCH_NAME = "overload_recovery.patch"
INFERENCE_PATCH_NAME = "inference_admission.patch"
PATCH_NAMES = (PATCH_NAME, MANAGED_PATCH_NAME, ULTRA_PATCH_NAME, HELPER_PATCH_NAME,
               RUNTIME_POLICY_PATCH_NAME, OVERLOAD_PATCH_NAME, INFERENCE_PATCH_NAME)
UPSTREAM_LOCK_SHA256 = "0cc3dc3dd8dd7a0941d6b8412ce6f915186345ee171011d92cc0a035a43ae6ab"
EFFECTIVE_LOCK_SHA256 = "3237055d1a9e410b063832df0a49d497f0a195356f4ef409824501888362f867"
WORKSPACE_PACKAGE_COUNT = 180
REGRESSION = "fresh_child_helper_dynamic_tool_inheritance"
REGRESSION_FILE = "verify_dynamic_tool_inheritance.py"
CANCELLATION_REGRESSION = "native_command_cancellation_and_shutdown"
CANCELLATION_REGRESSION_FILE = "verify_command_cancellation.py"
CANCELLATION_CASE_COUNT = 3
MANAGED_REGRESSION = "managed_participant_control_and_custody"
MANAGED_REGRESSION_FILE = "verify_managed_participant_control.py"
MANAGED_REGRESSION_SCHEMA = "rh.managed_participant_control.v1"
MANAGED_CASES = ("non_tty_fence_and_custody", "pty_fence_and_custody")
MANAGED_CASE_COUNT = len(MANAGED_CASES)
MANAGED_RUNTIME_POLICY_INPUT = {
    "version": 1, "status": "passed", "actors": ["other", "target"],
    "canonical_developer_messages": 2, "provider_developer_observations": 2,
    "reconcile_no_duplicates": True, "kind_mismatch_rejections": 6,
    "held_provider_requests": 0, "legacy_user_role_verified": True,
}
ULTRA_REGRESSION = "ultra_effort_fail_closed"
ULTRA_REGRESSION_FILE = "verify_ultra_effort.py"
ULTRA_REGRESSION_SCHEMA = "rh.ultra_effort.v1"
ULTRA_EFFORT_POLICY = "explicit_catalog_mapping_no_fallback_v1"
ULTRA_CASES = (
    "valid_catalog_fresh_resume", "valid_catalog_compaction", "inherited_child_helper", "missing_mapping",
    "unsupported_mapping", "missing_ultra_support", "ineligible_none",
    "ineligible_minimal", "ineligible_persistent", "ineligible_ultra", "ineligible_custom",
    "required_turn_override", "required_config_override", "required_model_override",
    "required_child_override", "required_resume_override", "generic_max_unchanged",
    "configured_mixed_child_helper", "mixed_wrong_root", "mixed_wrong_child",
    "required_disabled_delegation", "required_non_v2_delegation", "required_proactive_mode_override",
    "incomplete_process_policy", "invalid_process_policy",
    "valid_persistent_root_and_helper", "missing_persistent_support",
    "persistent_turn_override", "persistent_child_override",
)
ULTRA_CASE_COUNT = len(ULTRA_CASES)
ULTRA_CATALOG = Path("systems/workstation_control/services/rh-mission-host/assets/codex-model-catalog.0.177.4.json")
HELPER_REGRESSION = "native-helper-lifecycle"
HELPER_REGRESSION_FILE = "verify_native_helper_lifecycle.mjs"
HELPER_REGRESSION_SCHEMA = "workstation_control.native_helper_lifecycle_verification.v1"
HELPER_POLICY = "parent_owned_family_custody_v1"
HELPER_CASES = (
    "child_inherits_before_first_inference", "held_family_blocks_child_inference",
    "held_family_blocks_child_tools", "late_spawn_joins_held_family", "child_has_distinct_custody",
    "child_command_and_code_mode_custody", "helper_interrupt_and_resume", "family_quiescence_census",
)
HELPER_CASE_COUNT = len(HELPER_CASES)
HELPER_REASONING_POLICIES = (("ultra", "ultra"), ("ultra", "max"))
HELPER_COLD_RECOVERY_CASE = "helper_interrupt_and_resume"
HELPER_COLD_EFFORT = "max"
SOURCE_FILES = ("build_recipe.py", *PATCH_NAMES, REGRESSION_FILE,
                CANCELLATION_REGRESSION_FILE, MANAGED_REGRESSION_FILE, ULTRA_REGRESSION_FILE,
                HELPER_REGRESSION_FILE)
BINARY_NAMES = ("codex", "codex-code-mode-host")
COMPANION_VERSION = UPSTREAM_VERSION
COMPANION_URL = f"https://registry.npmjs.org/@openai/codex/-/codex-{COMPANION_VERSION}-linux-x64.tgz"
COMPANION_INTEGRITY = "sha512-DRvCCqRt4krDATyxcEYVHHniCshGkSlDOAyZXp0APe1y9F3ZFlDnNKZSnGVtQVUPhjR/h5t4GeT8jCp/kUnfFw=="
COMPANION_MEMBER = "package/vendor/x86_64-unknown-linux-musl/bin/codex-code-mode-host"
BUILD_ENV = {
    "CARGO_INCREMENTAL": "0",
    "CARGO_NET_GIT_FETCH_WITH_CLI": "true",
    "CARGO_PROFILE_RELEASE_DEBUG": "0",
    "CARGO_PROFILE_RELEASE_STRIP": "symbols",
    "RUSTFLAGS": "-C link-arg=-fuse-ld=lld",
    "RUST_BACKTRACE": "1",
    "RUSTC_LOG": "rustc_codegen_llvm::back::lto=info,rustc_codegen_ssa::back::link=info",
    "RUSTC_LOG_COLOR": "never",
}
INHERITED_BUILD_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
BUILD_COMMAND = [
    "cargo", "build", "--locked", "--offline", "--release", "--target", TARGET,
    "-p", "codex-cli", "--bin", "codex", "--message-format=json-render-diagnostics", "--timings",
]
STOP_GRACE_SECONDS = 30
PROGRESS_INTERVAL_SECONDS = 5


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
        "managed_patch_id": MANAGED_PATCH_ID,
        "managed_patch_file": MANAGED_PATCH_NAME,
        "ultra_patch_id": ULTRA_PATCH_ID,
        "ultra_patch_file": ULTRA_PATCH_NAME,
        "helper_patch_id": HELPER_PATCH_ID,
        "helper_patch_file": HELPER_PATCH_NAME,
        "runtime_policy_patch_id": RUNTIME_POLICY_PATCH_ID,
        "runtime_policy_patch_file": RUNTIME_POLICY_PATCH_NAME,
        "overload_patch_id": "rh-overload-recovery-v1",
        "overload_patch_file": OVERLOAD_PATCH_NAME,
        "inference_patch_id": "rh-inference-admission-v1",
        "inference_patch_file": INFERENCE_PATCH_NAME,
        "lock_normalization": {
            "kind": "pinned-workspace-release-version-and-core-digest",
            "core_digest_dependency": "sha2 0.10.9",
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
        "cancellation_regression_recipe": {
            "name": CANCELLATION_REGRESSION,
            "file": CANCELLATION_REGRESSION_FILE,
            "cases": CANCELLATION_CASE_COUNT,
        },
        "managed_regression_recipe": {
            "name": MANAGED_REGRESSION,
            "file": MANAGED_REGRESSION_FILE,
            "schema": MANAGED_REGRESSION_SCHEMA,
            "cases": MANAGED_CASE_COUNT,
            "case_names": list(MANAGED_CASES),
            "runtime_policy_input": {**MANAGED_RUNTIME_POLICY_INPUT,
                                     "actors": list(MANAGED_RUNTIME_POLICY_INPUT["actors"])},
        },
        "ultra_regression_recipe": {
            "name": ULTRA_REGRESSION,
            "file": ULTRA_REGRESSION_FILE,
            "schema": ULTRA_REGRESSION_SCHEMA,
            "policy": ULTRA_EFFORT_POLICY,
            "catalog_file": ULTRA_CATALOG.as_posix(),
            "cases": ULTRA_CASE_COUNT,
            "case_names": list(ULTRA_CASES),
        },
        "helper_regression_recipe": {
            "name": HELPER_REGRESSION,
            "file": HELPER_REGRESSION_FILE,
            "schema": HELPER_REGRESSION_SCHEMA,
            "policy": HELPER_POLICY,
            "catalog_file": ULTRA_CATALOG.as_posix(),
            "cases": HELPER_CASE_COUNT,
            "case_names": list(HELPER_CASES),
            "reasoning_policies": [{"rootEffort": root, "helperEffort": helper}
                                   for root, helper in HELPER_REASONING_POLICIES],
            "cold_recovery": {"case": HELPER_COLD_RECOVERY_CASE, "helperEffort": HELPER_COLD_EFFORT},
        },
        "build_recovery": {
            "mode": "--resume-build",
            "scope": "same source, work root and toolchain after clean stop",
            "signals": ["SIGINT", "SIGTERM"],
            "progress_file": "build-progress.json",
            "qualification": "operator must demonstrate stop/resume and cost-bearing replay before a long build",
        },
        "binary_names": list(BINARY_NAMES),
        "companion_origin": {
            "package": f"@openai/codex@{COMPANION_VERSION}-linux-x64",
            "url": COMPANION_URL,
            "integrity": COMPANION_INTEGRITY,
            "member": COMPANION_MEMBER,
        },
        "effects": "fetch pinned dependencies, compile offline, test with local mocks and write a runtime",
        "does_not": "deploy, install globally, use production accounts, invoke a model, run full suites",
    }


def atomic_json(path: Path, value: dict) -> None:
    """Publish a complete durable receipt, never a truncated current record."""
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    created = False
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            created = True
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        if created:
            temporary.unlink(missing_ok=True)


@contextmanager
def workspace_lock(work: Path):
    """The kernel, not a stale PID file, excludes another recipe writer."""
    import fcntl
    descriptor = os.open(work / ".build-recipe.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError("Native work lock has unexpected custody")
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


class BuildInterrupted(Exception):
    def __init__(self, signum: int, *, forced: bool, group_empty: bool):
        super().__init__(f"Native command interrupted by {signal.Signals(signum).name}")
        self.signum = signum
        self.forced = forced
        self.group_empty = group_empty


class BuildProgress:
    """Cargo observations, not a substitute cache cursor or invented ETA."""
    def __init__(self, work: Path, attempt: dict):
        self.path = work / "build-progress.json"
        self.units: set[str] = set()
        self.last_write = 0.0
        self.value = {
            "schema": "rh-native-codex-build-progress.v1", "attempt": attempt,
            "started_at_unix": time.time(), "last_meaningful_at_unix": None,
            "completed_artifact_units": 0, "new_artifact_units": 0, "reused_artifact_units": 0,
            "cargo_units_completed": None, "cargo_units_total": None, "active_units": None,
            "remaining_seconds": None, "status": "building",
        }
        self.save(force=True)

    def line(self, line: str) -> None:
        plain = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line).strip()
        counter = re.search(r"Building\s+\[[^\]]*\]\s*(\d+)/(\d+)(?::\s*(.*))?", plain)
        changed = False
        if counter:
            completed, total = int(counter[1]), int(counter[2])
            if 0 <= completed <= total:
                changed = completed != self.value["cargo_units_completed"]
                self.value.update(cargo_units_completed=completed, cargo_units_total=total,
                                  active_units=(counter[3] or "")[:512])
        if plain.startswith("{"):
            try:
                item = json.loads(plain)
            except ValueError:
                item = {}
            if isinstance(item, dict) and item.get("reason") == "compiler-artifact":
                key = json.dumps([item.get(name) for name in
                                  ("package_id", "target", "profile", "features")], sort_keys=True)
                if key not in self.units:
                    self.units.add(key)
                    self.value["completed_artifact_units"] += 1
                    field = "reused_artifact_units" if item.get("fresh") is True else "new_artifact_units"
                    self.value[field] += 1
                    changed = True
        if changed:
            self.value["last_meaningful_at_unix"] = time.time()
        self.save()

    def save(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self.last_write >= PROGRESS_INTERVAL_SECONDS:
            self.value["observed_at_unix"] = time.time()
            self.value["elapsed_seconds"] = self.value["observed_at_unix"] - self.value["started_at_unix"]
            atomic_json(self.path, self.value)
            self.last_write = now


def group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False


def signal_group(pgid: int, signum: int) -> None:
    try:
        os.killpg(pgid, signum)
    except ProcessLookupError:
        pass


def run(command: list[str], cwd: Path, env: dict[str, str], log_path: Path,
        *, progress: BuildProgress | None = None) -> str:
    """Flush real output; stop the owned group without a build-lifetime timeout."""
    rendered = subprocess.list2cmdline(command)
    print(f"+ {rendered}", flush=True)
    chunks: deque[str] = deque(maxlen=4096)
    requested = 0

    def request_stop(signum, _frame):
        nonlocal requested
        requested = requested or signum

    process = None
    stop_at = None
    forced = False
    with log_path.open("a", encoding="utf-8") as log:
        previous = {number: signal.signal(number, request_stop) for number in (signal.SIGTERM, signal.SIGINT)}
        try:
            log.write(f"\n[{time.time():.6f}] + {rendered}\n")
            log.flush()
            process = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            assert process.stdout is not None
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            pending = ""
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while selector.get_map() or process.poll() is None or (requested and group_exists(process.pid)):
                    if not requested and process.poll() is not None and group_exists(process.pid):
                        raise RuntimeError("Native command leader exited with live owned descendants")
                    if requested and stop_at is None:
                        stop_at = time.monotonic()
                        signal_group(process.pid, requested)
                    if stop_at is not None and time.monotonic() - stop_at > STOP_GRACE_SECONDS:
                        forced = True
                        signal_group(process.pid, signal.SIGKILL)
                        # A surviving pipe holder is not allowed to hide an
                        # unclean stop. Never resume an uncertain stop.
                        if time.monotonic() - stop_at > STOP_GRACE_SECONDS + 5:
                            break
                    for key, _ in selector.select(0.5):
                        raw = os.read(key.fd, 65536)
                        if not raw:
                            selector.unregister(key.fileobj)
                            continue
                        text = decoder.decode(raw)
                        log.write(text)
                        log.flush()
                        chunks.append(text)
                        pending += text
                        lines = re.split(r"[\r\n]", pending)
                        pending = lines.pop()
                        if progress:
                            for line in lines:
                                progress.line(line)
                        if len(pending) > 4 * 1024 * 1024:
                            pending = ""  # Raw diagnostics remain in build.log.
                    if progress:
                        progress.save()
                if pending and progress:
                    progress.line(pending)
            return_code = process.wait(timeout=5)
            if requested:
                raise BuildInterrupted(requested, forced=forced, group_empty=not group_exists(process.pid))
            if group_exists(process.pid):
                raise RuntimeError("Native command leader exited with live owned descendants")
            if return_code:
                print("Native command failed; diagnostic tail:\n" + "".join(chunks)[-8192:],
                      file=sys.stderr, flush=True)
                raise subprocess.CalledProcessError(return_code, command)
        finally:
            if process is not None:
                if group_exists(process.pid):
                    signal_group(process.pid, signal.SIGTERM)
                    deadline = time.monotonic() + (5 if forced else STOP_GRACE_SECONDS)
                    while group_exists(process.pid) and time.monotonic() < deadline:
                        process.poll()  # Reap the leader independently of descendants.
                        time.sleep(0.05)
                    if group_exists(process.pid):
                        signal_group(process.pid, signal.SIGKILL)
                if process.poll() is None:
                    try:
                        process.wait(timeout=STOP_GRACE_SECONDS)
                    except subprocess.TimeoutExpired:
                        signal_group(process.pid, signal.SIGKILL)
                        process.wait(timeout=5)
                if process.stdout is not None:
                    process.stdout.close()
            for number, handler in previous.items():
                signal.signal(number, handler)
            if progress:
                progress.save(force=True)
    if requested:
        raise BuildInterrupted(requested, forced=forced,
                               group_empty=process is not None and not group_exists(process.pid))
    return "".join(chunks)


def copy_official_companion(work: Path, native: Path) -> None:
    """Extract only the unchanged companion from the integrity-pinned archive."""
    archive_path = work / f"codex-{COMPANION_VERSION}-linux-x64.tgz"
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
    """Bind this release's local package versions and Core's pinned mail-digest dependency.

    The 180 source-less path packages inherit the release workspace version,
    but Cargo.lock still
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
            if package["name"] == "codex-core":
                # The participant-mail projection verifies Host SHA-256 presentation digests.
                # Add a direct reference to the existing workspace crate and locked version.
                parts[index], edge = re.subn(r'^ "sha1 0\.10\.6",$',
                    ' "sha1 0.10.6",\n "sha2 0.10.9",', parts[index], flags=re.MULTILINE)
                if edge != 1:
                    raise RuntimeError("Pinned Core dependencies differ from the reviewed digest change")
    normalized = "".join(parts).encode("utf-8")
    if changed != WORKSPACE_PACKAGE_COUNT or hashlib.sha256(normalized).hexdigest() != EFFECTIVE_LOCK_SHA256:
        raise RuntimeError("Internal release-version correction did not match the reviewed effective lock")
    return normalized


def save_receipt(work: Path, receipt: dict) -> None:
    atomic_json(work / "result.json", receipt)


def load_receipt(work: Path, source_ref: str, *, expected_status: str | tuple[str, ...]) -> dict:
    receipt = json.loads((work / "result.json").read_text(encoding="utf-8"))
    patch = Path(__file__).resolve().with_name(PATCH_NAME)
    managed_patch = Path(__file__).resolve().with_name(MANAGED_PATCH_NAME)
    ultra_patch = Path(__file__).resolve().with_name(ULTRA_PATCH_NAME)
    helper_patch = Path(__file__).resolve().with_name(HELPER_PATCH_NAME)
    runtime_policy_patch = Path(__file__).resolve().with_name(RUNTIME_POLICY_PATCH_NAME)
    statuses = (expected_status,) if isinstance(expected_status, str) else expected_status
    if (not isinstance(receipt, dict) or receipt.get("source_ref") != source_ref
            or receipt.get("status") not in statuses
            or any(receipt.get(key) != value for key, value in describe().items())
            or receipt.get("patch_sha256") != sha256(patch)
            or receipt.get("managed_patch_sha256") != sha256(managed_patch)
            or receipt.get("ultra_patch_sha256") != sha256(ultra_patch)
            or receipt.get("helper_patch_sha256") != sha256(helper_patch)
            or receipt.get("overload_patch_sha256") != sha256(patch.with_name(OVERLOAD_PATCH_NAME))
            or receipt.get("inference_patch_sha256") != sha256(patch.with_name(INFERENCE_PATCH_NAME))
            or receipt.get("runtime_policy_patch_sha256") != sha256(runtime_policy_patch)):
        raise ValueError("Native preparation does not match this exact source and phase")
    return receipt


def build_inputs(work: Path, env: dict[str, str], source_ref: str) -> dict:
    upstream = work / "upstream"

    def git(*args):
        return subprocess.run(["git", *args], cwd=upstream, env=env, check=True,
                              capture_output=True, timeout=30).stdout

    if git("rev-parse", "HEAD").decode().strip() != UPSTREAM_COMMIT:
        raise ValueError("Prepared native upstream commit changed")
    if git("ls-files", "--others"):
        raise ValueError("Prepared native source contains unbound untracked files")
    root = Path(__file__).resolve().parent
    effective_environment = {key: env.get(key) for key in
                             (*BUILD_ENV, *INHERITED_BUILD_ENV, "CARGO_BUILD_JOBS",
                              "HOME", "CARGO_TARGET_DIR", "CARGO_HOME", "RUSTUP_HOME")}
    info = work.stat()
    directories = {}
    for name in ("upstream", "target", "cargo", "rustup", "native", "home"):
        path = work / name
        entry = path.lstat()
        if not stat.S_ISDIR(entry.st_mode) or path.resolve(strict=True) != path:
            raise ValueError("Native source/cache directory was redirected: " + name)
        directories[name] = [entry.st_dev, entry.st_ino]
    return {
        "source_ref": source_ref, "work_root": str(work), "work_identity": [info.st_dev, info.st_ino],
        "directories": directories,
        "upstream_commit": UPSTREAM_COMMIT, "upstream_diff_sha256": hashlib.sha256(git("diff", "--binary", "HEAD")).hexdigest(),
        "cargo_lock_sha256": sha256(upstream / "codex-rs/Cargo.lock"),
        "source_files": {name: sha256(root / name) for name in SOURCE_FILES},
        "environment": effective_environment,
        "compiler": subprocess.run(["rustup", "run", RUST_TOOLCHAIN, "rustc", "-vV"], cwd=upstream,
                                   env=env, check=True, capture_output=True, text=True, timeout=30).stdout,
        "cargo": subprocess.run(["rustup", "run", RUST_TOOLCHAIN, "cargo", "-V"], cwd=upstream,
                                env=env, check=True, capture_output=True, text=True, timeout=30).stdout,
        "linker": subprocess.run(["ld.lld", "--version"], cwd=upstream,
                                 env=env, check=True, capture_output=True, text=True, timeout=30).stdout,
    }


def apply_source_patches(upstream: Path, env: dict[str, str], log_path: Path,
                         upstream_lock_sha256: str) -> None:
    """Bind each patch to the complete existing index and working tree."""
    for name in PATCH_NAMES:
        patch = Path(__file__).resolve().with_name(name)
        run(["git", "apply", "--check", "--index", str(patch)], upstream, env, log_path)
        # Git 2.43 can replace the baseline index when --intent-to-add applies
        # a patch. --index reads/preserves that baseline and binds new modules;
        # unrelated untracked files remain rejected by build_inputs.
        run(["git", "apply", "--index", str(patch)], upstream, env, log_path)
        if sha256(upstream / "codex-rs/Cargo.lock") != upstream_lock_sha256:
            raise RuntimeError(f"Native patch {name} must not alter upstream Cargo.lock")


def prepare_dependencies(work: Path, env: dict[str, str], receipt: dict) -> None:
    """Network-enabled fixed dependency preparation; no compiler or model call."""
    upstream = work / "upstream"
    upstream.mkdir()
    native = work / "native"
    native.mkdir()
    (work / "target").mkdir()
    log_path = work / "build.log"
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
        apply_source_patches(upstream, env, log_path, receipt["upstream_cargo_lock_sha256"])
        workspace = tomllib.loads((rust_root / "Cargo.toml").read_text(encoding="utf-8"))
        if workspace["workspace"]["package"]["version"] != UPSTREAM_VERSION:
            raise RuntimeError("The pinned upstream workspace release version changed")
        lockfile.write_bytes(normalized_workspace_lock(lockfile.read_bytes()))
        receipt["cargo_lock_sha256"] = sha256(lockfile)
        receipt["effective_cargo_lock_sha256"] = receipt["cargo_lock_sha256"]
        save_receipt(work, receipt)
        copy_official_companion(work, native)
        # Install the pinned toolchain in this build directory only.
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
        receipt.update(status="dependencies_prepared", last_completed_phase="dependencies")
        receipt["build_inputs"] = build_inputs(work, env, receipt["source_ref"])
    finally:
        save_receipt(work, receipt)


def build(work: Path, env: dict[str, str], receipt: dict) -> None:
    """Compile from the prepared dependency closure with external network denied."""
    rust_root = work / "upstream/codex-rs"
    if sha256(rust_root / "Cargo.lock") != EFFECTIVE_LOCK_SHA256:
        raise ValueError("Prepared native lockfile changed")
    progress = BuildProgress(work, receipt["build_attempts"][-1])
    build_env = {**env, "CARGO_TERM_PROGRESS_WHEN": "always", "CARGO_TERM_PROGRESS_WIDTH": "120",
                 "CARGO_TERM_COLOR": "never", "TERM": "xterm"}
    try:
        run(["rustup", "run", RUST_TOOLCHAIN, *BUILD_COMMAND], rust_root, build_env,
            work / "build.log", progress=progress)
    except BaseException:
        progress.value["status"] = "command_not_completed"
        raise
    else:
        progress.value["status"] = "compiled"
    finally:
        progress.save(force=True)
    if sha256(rust_root / "Cargo.lock") != EFFECTIVE_LOCK_SHA256:
        raise ValueError("Native compilation changed the pinned lockfile")
    native = work / "native"
    shutil.copy2(work / "target" / TARGET / "release" / "codex", native / "codex")
    (native / "codex").chmod(0o755)
    receipt.update(status="built", build_passed=True, last_completed_phase="build")


def managed_regression_summary(result: dict, binary_sha256: str) -> dict:
    """Require the actual complete native cases for the binary being assembled."""
    summary = {"name": MANAGED_REGRESSION, "passed": MANAGED_CASE_COUNT, "failed": 0, "ignored": 0}
    cases = result.get("cases") if isinstance(result, dict) else None

    def runtime_policy_observed(case: dict) -> bool:
        observation = case.get("runtime_policy_input")
        return (isinstance(observation, dict) and set(observation) == set(MANAGED_RUNTIME_POLICY_INPUT)
                and all(type(observation.get(key)) is type(value) and observation.get(key) == value
                        for key, value in MANAGED_RUNTIME_POLICY_INPUT.items()))

    if (not isinstance(result, dict) or result.get("schema") != MANAGED_REGRESSION_SCHEMA
            or result.get("status") != "passed" or result.get("binary_sha256") != binary_sha256
            or any(result.get(key) != value for key, value in summary.items())
            or not isinstance(cases, list) or len(cases) != MANAGED_CASE_COUNT
            or any(not isinstance(case, dict) for case in cases)
            or {case.get("case") for case in cases} != set(MANAGED_CASES)
            or any(case.get("status") != "passed" or case.get("cleanup_complete") is not True
                   or not runtime_policy_observed(case)
                   for case in cases)):
        raise RuntimeError("Managed participant check did not report all actual passing cases for this CLI")
    return summary


def ultra_regression_summary(result: dict, binary_sha256: str, catalog_sha256: str) -> dict:
    """Bind fail-closed behavior to every declared case on the actual CLI."""
    summary = {"name": ULTRA_REGRESSION, "passed": ULTRA_CASE_COUNT, "failed": 0, "ignored": 0}
    cases = result.get("cases") if isinstance(result, dict) else None
    if (not ULTRA_CASES or not isinstance(result, dict)
            or result.get("schema") != ULTRA_REGRESSION_SCHEMA
            or result.get("status") != "passed" or result.get("binary_sha256") != binary_sha256
            or result.get("catalog_sha256") != catalog_sha256
            or result.get("rh_ultra_effort_policy") != ULTRA_EFFORT_POLICY
            or any(result.get(key) != value for key, value in summary.items())
            or not isinstance(cases, list) or len(cases) != ULTRA_CASE_COUNT
            or any(not isinstance(case, dict) for case in cases)
            or {case.get("case") for case in cases} != set(ULTRA_CASES)
            or any(case.get("status") != "passed" or case.get("cleanup_complete") is not True
                   for case in cases)):
        raise RuntimeError("Ultra check did not report all actual passing cases and policy for this CLI")
    return summary


def helper_regression_summary(result: dict, binary_sha256: str, catalog_sha256: str) -> dict:
    """Require actual family ownership and custody cases for the assembled CLI."""
    summary = {"name": HELPER_REGRESSION, "passed": HELPER_CASE_COUNT, "failed": 0, "ignored": 0}
    cases = result.get("cases") if isinstance(result, dict) else None
    policies = [{"rootEffort": root, "helperEffort": helper}
                for root, helper in HELPER_REASONING_POLICIES]

    def complete_variants(case: dict) -> bool:
        variants = case.get("variants")
        return (isinstance(variants, list) and len(variants) == len(HELPER_REASONING_POLICIES)
                and all(isinstance(variant, dict) for variant in variants)
                and [(variant.get("root_effort"), variant.get("helper_effort"))
                     for variant in variants] == list(HELPER_REASONING_POLICIES)
                and all(variant.get("executed") is True and variant.get("status") == "passed"
                        and variant.get("cleanup_complete") is True for variant in variants)
                and (case.get("case") != HELPER_COLD_RECOVERY_CASE
                     or all(variant.get("cold_helper_effort") == HELPER_COLD_EFFORT for variant in variants)))

    if (not isinstance(result, dict) or result.get("schema_version") != HELPER_REGRESSION_SCHEMA
            or result.get("status") != "passed" or result.get("binary_sha256") != binary_sha256
            or result.get("catalog_sha256") != catalog_sha256
            or result.get("rh_native_helper_policy") != HELPER_POLICY
            or result.get("reasoning_policies") != policies
            or any(result.get(key) != value for key, value in summary.items())
            or not isinstance(cases, list) or len(cases) != HELPER_CASE_COUNT
            or any(not isinstance(case, dict) for case in cases)
            or {case.get("case") for case in cases} != set(HELPER_CASES)
            or any(case.get("status") != "passed" or case.get("cleanup_complete") is not True
                   or not complete_variants(case)
                   for case in cases)):
        raise RuntimeError("Helper check did not report all actual passing cases and policy for this CLI")
    return summary


def check(work: Path, env: dict[str, str], receipt: dict, catalog: Path) -> None:
    """Exercise a specific CLI and companion with isolated loopback fixtures."""
    native = work / "native"
    log_path = work / "build.log"
    regression_file = Path(__file__).resolve().with_name(REGRESSION_FILE)
    regression_result = work / "native-regression.json"
    run([sys.executable, "-I", "-B", str(regression_file), "--expected-version", UPSTREAM_VERSION, "--codex", str(native / "codex"),
         "--result", str(regression_result)], work, env, log_path)
    native_result = json.loads(regression_result.read_text(encoding="utf-8"))
    expected = {"status": "passed", "name": REGRESSION, "passed": 1, "failed": 0, "ignored": 0}
    if any(native_result.get(key) != value for key, value in expected.items()):
        raise RuntimeError("Focused native regression did not report its actual passing execution")
    receipt["regression"] = {"name": REGRESSION, "passed": 1, "failed": 0, "ignored": 0}
    receipt["regression_result_sha256"] = sha256(regression_result)
    receipt["regression_file_sha256"] = sha256(regression_file)
    cancellation_file = Path(__file__).resolve().with_name(CANCELLATION_REGRESSION_FILE)
    cancellation_result = work / "cancellation-regression.json"
    run([sys.executable, "-I", "-B", str(cancellation_file), "--expected-version", UPSTREAM_VERSION, "--codex", str(native / "codex"),
         "--work-root", str(work / "cancellation-regression-fixture"),
         "--result", str(cancellation_result)], work, env, log_path)
    cancellation = json.loads(cancellation_result.read_text(encoding="utf-8"))
    expected_cancellation = {"status": "passed", "name": CANCELLATION_REGRESSION,
                             "passed": CANCELLATION_CASE_COUNT, "failed": 0, "ignored": 0}
    cases = cancellation.get("cases", [])
    if (cancellation.get("schema") != "rh.native_command_cancellation.v1"
            or any(cancellation.get(key) != value for key, value in expected_cancellation.items())
            or not isinstance(cases, list) or len(cases) != CANCELLATION_CASE_COUNT
            or {case.get("case") for case in cases} !=
               {"non_tty_ctrl_c", "pty_ctrl_c", "non_tty_live_term"}
            or any(case.get("status") != "passed" or case.get("cleanup_complete") is not True
                   for case in cases)):
        raise RuntimeError("Native cancellation check did not report all actual passing cases")
    receipt["cancellation_regression"] = {key: value for key, value in expected_cancellation.items()
                                        if key != "status"}
    receipt["cancellation_regression_file_sha256"] = sha256(cancellation_file)
    receipt["cancellation_regression_result_sha256"] = sha256(cancellation_result)
    receipt["binaries"] = {
        name: {"sha256": sha256(native / name), "size_bytes": (native / name).stat().st_size,
               "origin": "patched-source-build" if name == "codex" else "official-npm-platform"}
        for name in BINARY_NAMES
    }
    if cancellation.get("binary_sha256") != receipt["binaries"]["codex"]["sha256"]:
        raise RuntimeError("Native cancellation result does not identify the assembled CLI")
    managed_file = Path(__file__).resolve().with_name(MANAGED_REGRESSION_FILE)
    managed_result = work / "managed-regression.json"
    run([sys.executable, "-I", "-B", str(managed_file), "--expected-version", UPSTREAM_VERSION, "--codex", str(native / "codex"),
         "--work-root", str(work / "managed-regression-fixture"),
         "--result", str(managed_result)], work, env, log_path)
    managed = json.loads(managed_result.read_text(encoding="utf-8"))
    receipt["managed_regression"] = managed_regression_summary(managed, receipt["binaries"]["codex"]["sha256"])
    receipt["managed_regression_file_sha256"] = sha256(managed_file)
    receipt["managed_regression_result_sha256"] = sha256(managed_result)
    ultra_file = Path(__file__).resolve().with_name(ULTRA_REGRESSION_FILE)
    ultra_catalog = catalog
    ultra_catalog_sha256 = sha256(ultra_catalog)
    ultra_result = work / "ultra-regression.json"
    run([sys.executable, "-I", "-B", str(ultra_file), "--expected-version", UPSTREAM_VERSION, "--codex", str(native / "codex"),
         "--catalog", str(ultra_catalog),
         "--work-root", str(work / "ultra-regression-fixture"),
         "--result", str(ultra_result)], work, env, log_path)
    ultra = json.loads(ultra_result.read_text(encoding="utf-8"))
    if sha256(ultra_catalog) != ultra_catalog_sha256:
        raise RuntimeError("Ultra qualification catalog changed during the actual check")
    receipt["ultra_regression"] = ultra_regression_summary(
        ultra, receipt["binaries"]["codex"]["sha256"], ultra_catalog_sha256)
    receipt["ultra_catalog_sha256"] = ultra_catalog_sha256
    receipt["ultra_regression_file_sha256"] = sha256(ultra_file)
    receipt["ultra_regression_result_sha256"] = sha256(ultra_result)
    helper_file = Path(__file__).resolve().with_name(HELPER_REGRESSION_FILE)
    helper_result = work / "helper-regression.json"
    run(["node", str(helper_file), "--expected-version", UPSTREAM_VERSION, "--codex", str(native / "codex"),
         "--catalog", str(ultra_catalog),
         "--work-root", str(work / "helper-regression-fixture"),
         "--result", str(helper_result)], work, env, log_path)
    helper = json.loads(helper_result.read_text(encoding="utf-8"))
    if sha256(ultra_catalog) != ultra_catalog_sha256:
        raise RuntimeError("Helper qualification catalog changed during the actual check")
    receipt["helper_regression"] = helper_regression_summary(
        helper, receipt["binaries"]["codex"]["sha256"], ultra_catalog_sha256)
    receipt["helper_catalog_sha256"] = ultra_catalog_sha256
    receipt["helper_regression_file_sha256"] = sha256(helper_file)
    receipt["helper_regression_result_sha256"] = sha256(helper_result)
    receipt["version_output"] = run([str(native / "codex"), "--version"], native, env, log_path).strip()
    if receipt["version_output"] != f"codex-cli {UPSTREAM_VERSION}":
        raise RuntimeError("Built CLI reports an unexpected upstream version")
    receipt["elf_dependencies"] = run(["ldd", str(native / "codex")], native, env, log_path)


# Standalone orchestration. The five native verifier programs and all seven
# source patches are used unchanged. Nothing in this driver selects a service,
# account, credential directory or research database.
ROOT = Path(__file__).resolve().parent
RELEASE = ROOT.parents[3]
FIXTURE = ULTRA_CATALOG.parent.parent / "test-fixtures" / ULTRA_CATALOG.name
PATCH_FIELDS = dict(zip(("patch", "managed_patch", "ultra_patch", "helper_patch",
                         "runtime_policy_patch", "overload_patch", "inference_patch"), PATCH_NAMES, strict=True))
UPSTREAM_FILES = ("LICENSE", "NOTICE")
COMPANION_SHA256 = "474a5207b4124f527318bf391460727269e56a9654238f412009926824e62052"


def sources() -> dict:
    return {key + "_sha256": sha256(ROOT / name) for key, name in PATCH_FIELDS.items()}


def attribution(directory: Path) -> dict:
    files = {name: sha256(directory / name) for name in UPSTREAM_FILES}
    if files != {name: sha256(ROOT / "upstream" / name) for name in UPSTREAM_FILES}:
        raise ValueError("Upstream license or attribution does not match this release")
    return files


def context(path: Path, *, offline: bool) -> tuple[Path, dict[str, str]]:
    if platform.system() != "Linux" or platform.machine() != "x86_64" or os.geteuid() == 0:
        raise ValueError("Use an unprivileged account on Linux x86_64")
    if offline and {device.name for device in Path("/sys/class/net").iterdir()} != {"lo"}:
        raise ValueError("Run compilation and checks in an isolated network namespace with loopback only")
    path = path.absolute()
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or path.resolve(strict=True) != path
            or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("Use a private directory you own with mode 0700 and no symlink components")
    if RELEASE == path or RELEASE in path.parents or path in RELEASE.parents:
        raise ValueError("Keep the build directory separate from the source tree")
    env = {name: os.environ[name] for name in INHERITED_BUILD_ENV if name in os.environ}
    if not env.get("PATH"):
        raise ValueError("Supply a trusted tool PATH")
    env.update(BUILD_ENV, HOME=str(path / "home"), CARGO_TARGET_DIR=str(path / "target"),
               CARGO_HOME=str(path / "cargo"), RUSTUP_HOME=str(path / "rustup"),
               GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1")
    return path, env


def qualify(work: Path, env: dict, built: dict, *, fixture: bool) -> dict:
    """Keep each run separate so a failed check leaves the compiled output intact."""
    relative = FIXTURE if fixture else ULTRA_CATALOG
    catalog = RELEASE / relative
    if not catalog.is_file() or catalog.resolve(strict=True) != catalog:
        raise ValueError(f"Missing or redirected model catalog: {relative}")
    if not fixture and sha256(catalog) == sha256(RELEASE / FIXTURE):
        raise ValueError("The synthetic catalog is allowed only with --check-fixture")
    root = work / (("fixture-" if fixture else "check-") + str(time.time_ns()))
    native = root / "native"
    native.mkdir(parents=True, mode=0o700)
    home = root / "home"
    home.mkdir()
    print(f"Check directory: {root}", flush=True)
    # Keep compiler paths, invocation identifiers and logs private. Export the
    # selected source identities, effective recipe, test summaries and binary IDs.
    receipt = {**describe(), **sources(), "source_ref": built["source_ref"],
               "build_passed": True, "execution_plan": built["execution_plan"],
               "catalog_kind": "fixture" if fixture else "operator",
               "status": "checking", "started_at_unix": time.time()}
    for key in ("cargo_lock_sha256", "upstream_cargo_lock_sha256", "effective_cargo_lock_sha256",
                "rust_toolchain_file_sha256", "rustc_version", "cargo_version"):
        receipt[key] = built[key]
    for key in ("ultra_regression_recipe", "helper_regression_recipe"):
        receipt[key]["catalog_file"] = relative.as_posix()
    receipt["source_files"] = built["build_inputs"]["source_files"]
    receipt["upstream_diff_sha256"] = built["build_inputs"]["upstream_diff_sha256"]
    save_receipt(root, receipt)
    try:
        for name in BINARY_NAMES:
            shutil.copy2(work / "native" / name, native / name)
            if sha256(native / name) != built["built_sha256"][name]:
                raise ValueError("The selected CLI or companion has changed since compilation")
        check(root, {**env, "HOME": str(home)}, receipt, catalog)
        for name in BINARY_NAMES:
            if receipt["binaries"][name]["sha256"] != built["built_sha256"][name]:
                raise RuntimeError("Checked runtime differs from the prepared binary")
        if (receipt["ultra_catalog_sha256"] != sha256(catalog)
                or receipt["helper_catalog_sha256"] != sha256(catalog)):
            raise ValueError("The selected catalog changed during qualification")
        for name in UPSTREAM_FILES:
            shutil.copy2(work / "upstream" / name, native / name)
        receipt["license_files"] = attribution(native)
        receipt.update(status="fixture_passed" if fixture else "passed", finished_at_unix=time.time())
        # A synthetic run is deliberately incapable of issuing an installable receipt.
        if not fixture:
            atomic_json(native / "runtime-identity.json", receipt)
    except BaseException as exc:
        receipt.update(status="failed", error=str(exc), finished_at_unix=time.time())
        raise
    finally:
        save_receipt(root, receipt)
    return {"status": receipt["status"], "runtime": str(native), "result": str(root / "result.json")}


def execute(args) -> dict:
    work, env = context(args.work_root, offline=not args.prepare_dependencies)
    with workspace_lock(work):
        if args.prepare_dependencies:
            if any(item.name != ".build-recipe.lock" for item in work.iterdir()):
                raise ValueError("Dependency preparation requires a new, empty build directory")
            (work / "home").mkdir()
            receipt = {**describe(), **sources(), "source_ref": args.source_ref,
                       "started_at_unix": time.time(), "status": "preparing_dependencies",
                       "phase": "dependencies", "build_attempts": [],
                       "execution_plan": {"build_jobs": args.build_jobs}}
        else:
            expected = ("interrupted", "failed") if args.resume_build else (
                "dependencies_prepared" if args.build else "built")
            receipt = load_receipt(work, args.source_ref, expected_status=expected)
        jobs = receipt["execution_plan"]["build_jobs"]
        if jobs is not None:
            env["CARGO_BUILD_JOBS"] = str(jobs)
        if not args.prepare_dependencies:
            if build_inputs(work, env, args.source_ref) != receipt["build_inputs"]:
                raise ValueError("Prepared inputs, work directory, tools or environment changed")
            if sha256(work / "native" / "codex-code-mode-host") != COMPANION_SHA256:
                raise ValueError("The verified companion changed after preparation")
            attribution(work / "upstream")
        if args.check or args.check_fixture:
            return qualify(work, env, receipt, fixture=args.check_fixture)
        if args.resume_build and (receipt.get("phase") != "build" or receipt.get("resumable") is not True):
            raise ValueError("Cannot resume a build without a recorded clean stop or a settled Cargo error")
        if not args.prepare_dependencies:
            receipt.update(status="building", phase="build", resumable=False)
            receipt.pop("error", None)
            receipt["build_attempts"].append({"pid": os.getpid(), "started_at_unix": time.time(),
                                              "status": "building", "resumed": args.resume_build})
        save_receipt(work, receipt)
        try:
            if args.prepare_dependencies:
                prepare_dependencies(work, env, receipt)
                if sha256(work / "native" / "codex-code-mode-host") != COMPANION_SHA256:
                    raise ValueError("Unexpected companion bytes in the verified archive")
                attribution(work / "upstream")
            else:
                build(work, env, receipt)
                if build_inputs(work, env, args.source_ref) != receipt["build_inputs"]:
                    raise ValueError("Inputs changed during compilation")
                receipt["built_sha256"] = {name: sha256(work / "native" / name) for name in BINARY_NAMES}
        except BuildInterrupted as exc:
            receipt.update(status="interrupted", error=str(exc), resumable=exc.group_empty and not exc.forced)
            raise
        except BaseException as exc:
            receipt.update(status="failed", error=str(exc), resumable=isinstance(exc, subprocess.CalledProcessError))
            raise
        finally:
            if not args.prepare_dependencies:
                receipt["build_attempts"][-1].update(status=receipt["status"], finished_at_unix=time.time())
            save_receipt(work, receipt)
        return {"status": receipt["status"], "result": str(work / "result.json")}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--describe", action="store_true", help="Print pinned inputs and check scope without executing")
    mode.add_argument("--prepare-dependencies", action="store_true", help="Fetch pinned public dependencies in a new directory")
    mode.add_argument("--build", action="store_true", help="Compile with Cargo offline and private loopback")
    mode.add_argument("--resume-build", action="store_true", help="Resume after a recorded clean stop or Cargo failure")
    mode.add_argument("--check-fixture", action="store_true", help="Check with synthetic metadata, without an installable receipt")
    mode.add_argument("--check", action="store_true", help="Check with your imported metadata and produce a verified runtime")
    parser.add_argument("--work-root", type=Path, help="Private 0700 scratch directory, empty on first preparation")
    parser.add_argument("--source-ref", help="Apeiros Git commit for this build, 40 lowercase hexadecimal digits")
    parser.add_argument("--build-jobs", type=int, help="Optional Cargo jobs for preparation and later build (default Cargo selection)")
    args = parser.parse_args()
    if args.describe:
        if any(x is not None for x in (args.work_root, args.source_ref, args.build_jobs)):
            parser.error("--describe takes no execution inputs")
        print(json.dumps({**describe(), **sources()}, indent=2))
        return 0
    if args.work_root is None or not re.fullmatch("[0-9a-f]{40}", args.source_ref or ""):
        parser.error("Supply --work-root and the Apeiros commit as --source-ref")
    if args.build_jobs is not None and (not args.prepare_dependencies or args.build_jobs < 1):
        parser.error("--build-jobs must be positive and supplied only at dependency preparation")
    os.umask(0o077)
    try:
        result = execute(args)
    except BuildInterrupted as error:
        print(error, file=sys.stderr)
        return 128 + error.signum
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
