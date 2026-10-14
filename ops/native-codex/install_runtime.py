"""Verify or copy the exact supported Codex runtime without running its binaries.

No download, build, account access or service activation is performed. A receipt
binds files to a completed build; obtain that receipt from a trusted builder.
An independently supplied identity digest also authenticates the selected receipt.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import stat

import build_recipe


RUNTIME_FILES = (*build_recipe.BINARY_NAMES, "runtime-identity.json", "LICENSE", "NOTICE")
# Descriptive deployment wording is deliberately excluded. These fields identify
# the native dependency itself and permit reuse across unrelated Host changes.
IDENTITY_FIELDS = (
    "schema", "upstream_url", "upstream_commit", "upstream_version", "patch_id",
    "patch_file", "lock_normalization", "rust_toolchain", "target", "profile",
    "build_environment", "build_command", "regression_recipe", "binary_names",
    "companion_origin",
)


def ordinary_file(path: Path) -> None:
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise ValueError(f"Expected an ordinary runtime file: {path.name}")


def ordinary_directory(path: Path) -> Path:
    path = path.absolute()
    if path.is_symlink() or not path.is_dir() or path.resolve(strict=True) != path:
        raise ValueError("Runtime must be an existing directory without symlink components")
    return path


def verify_runtime(runtime: Path, expected_identity_sha256: str | None = None) -> dict:
    runtime = ordinary_directory(runtime)
    for name in RUNTIME_FILES:
        ordinary_file(runtime / name)
    identity_path = runtime / "runtime-identity.json"
    identity_hash = build_recipe.sha256(identity_path)
    if expected_identity_sha256 is not None:
        if re.fullmatch(r"[0-9a-f]{64}", expected_identity_sha256) is None:
            raise ValueError("Expected identity SHA256 must contain 64 lowercase hex characters")
        if identity_hash != expected_identity_sha256:
            raise ValueError("Runtime identity does not match the selected trusted receipt")
    receipt = json.loads(identity_path.read_text(encoding="utf-8"))
    expected = build_recipe.describe()
    if (not isinstance(receipt, dict) or receipt.get("status") != "passed"
            or receipt.get("build_passed") is not True
            or not isinstance(receipt.get("source_ref"), str)
            or re.fullmatch(r"[0-9a-f]{40}", receipt["source_ref"]) is None
            or any(receipt.get(key) != expected[key] for key in IDENTITY_FIELDS)
            or receipt.get("version_output") != f"codex-cli {build_recipe.UPSTREAM_VERSION}"
            or receipt.get("regression") != {"name": build_recipe.REGRESSION,
                                             "passed": 1, "failed": 0, "ignored": 0}
            or receipt.get("upstream_cargo_lock_sha256") != build_recipe.UPSTREAM_LOCK_SHA256
            or receipt.get("effective_cargo_lock_sha256") != build_recipe.EFFECTIVE_LOCK_SHA256
            or receipt.get("cargo_lock_sha256") != build_recipe.EFFECTIVE_LOCK_SHA256):
        raise ValueError("Runtime does not identify the supported completed native build")
    owner = Path(__file__).resolve().parent
    if (receipt.get("patch_sha256") != build_recipe.sha256(owner / build_recipe.PATCH_NAME)
            or receipt.get("regression_file_sha256") != build_recipe.sha256(owner / build_recipe.REGRESSION_FILE)):
        raise ValueError("Runtime uses a different patch or focused native check")
    identities = receipt.get("binaries")
    if not isinstance(identities, dict) or set(identities) != set(build_recipe.BINARY_NAMES):
        raise ValueError("Runtime binary closure is incomplete")
    for name, identity in identities.items():
        path = runtime / name
        if identity != {
            "sha256": build_recipe.sha256(path), "size_bytes": path.stat().st_size,
            "origin": "patched-source-build" if name == "codex" else "official-npm-platform",
        }:
            raise ValueError(f"Runtime bytes differ from the selected build: {name}")
    for name in ("LICENSE", "NOTICE"):
        if (runtime / name).stat().st_size == 0:
            raise ValueError(f"Upstream attribution is empty: {name}")
        # New source builds bind attribution too. Older qualified receipts did
        # not record these digests; their original files must accompany reuse.
        if "license_files" in receipt:
            if receipt["license_files"].get(name) != build_recipe.sha256(runtime / name):
                raise ValueError(f"Upstream attribution differs from the build: {name}")
    return {
        "status": "verified", "runtime": str(runtime),
        "codex": str(runtime / "codex"), "identity_sha256": identity_hash,
        "upstream_version": build_recipe.UPSTREAM_VERSION,
        "upstream_commit": build_recipe.UPSTREAM_COMMIT,
        "patch_id": build_recipe.PATCH_ID, "target": build_recipe.TARGET,
        "build_source_ref": receipt["source_ref"],
        "binaries": identities,
    }


def install_runtime(source: Path, destination: Path,
                    expected_identity_sha256: str | None = None) -> dict:
    source = ordinary_directory(source)
    destination = ordinary_directory(destination)
    if any(destination.iterdir()):
        raise ValueError("Destination must be empty; never overwrite a running or existing runtime")
    verified = verify_runtime(source, expected_identity_sha256)
    for name in RUNTIME_FILES:
        with (source / name).open("rb") as incoming, (destination / name).open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing)
        (destination / name).chmod(0o755 if name in build_recipe.BINARY_NAMES else 0o644)
    # Verify the installed bytes, rather than assuming copying establishes it.
    return verify_runtime(destination, verified["identity_sha256"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    verify = modes.add_parser("verify", help="Check identity and bytes without executing the runtime")
    verify.add_argument("--runtime", required=True, type=Path)
    install = modes.add_parser("install", help="Copy only the five verified files into an empty destination")
    install.add_argument("--source", required=True, type=Path)
    install.add_argument("--destination", required=True, type=Path)
    for command in (verify, install):
        command.add_argument("--identity-sha256", help="SHA256 of runtime-identity.json obtained from the trusted builder")
    args = parser.parse_args()
    if args.mode == "verify":
        result = verify_runtime(args.runtime, args.identity_sha256)
    else:
        result = install_runtime(args.source, args.destination, args.identity_sha256)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
