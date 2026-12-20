"""Verify or install one trusted five-file runtime without executing its binaries."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat


spec = importlib.util.spec_from_file_location("apeiros_codex_recipe", Path(__file__).with_name("build_recipe.py"))
recipe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recipe)
RUNTIME_FILES = (*recipe.BINARY_NAMES, "runtime-identity.json", *recipe.UPSTREAM_FILES)


def ordinary_directory(path: Path) -> Path:
    path = path.absolute()
    if not path.is_dir() or path.resolve(strict=True) != path:
        raise ValueError("Use an existing directory without symlink components")
    return path


def same(actual, expected) -> bool:
    """Avoid accepting True, 1.0 or a decimal string as an integral case count."""
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def verify_runtime(runtime: Path, expected_identity_sha256: str | None = None) -> dict:
    runtime = ordinary_directory(runtime)
    if {entry.name for entry in runtime.iterdir()} != set(RUNTIME_FILES):
        raise ValueError("Expected only the two executables, identity receipt, LICENSE and NOTICE")
    for name in RUNTIME_FILES:
        metadata = (runtime / name).lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise ValueError(f"Expected a regular file without additional links: {name}")
    path = runtime / "runtime-identity.json"
    identity = recipe.sha256(path)
    if expected_identity_sha256 is not None and identity != expected_identity_sha256:
        raise ValueError("Runtime identity differs from the selected trusted receipt")
    receipt = json.loads(path.read_bytes())
    if not isinstance(receipt, dict):
        raise ValueError("Expected a complete runtime identity object")
    catalog = recipe.RELEASE / recipe.ULTRA_CATALOG
    if not catalog.is_file() or catalog.resolve(strict=True) != catalog:
        raise ValueError(f"Import your own model metadata first: {recipe.ULTRA_CATALOG}")
    catalog_digest = recipe.sha256(catalog)
    if catalog_digest == recipe.sha256(recipe.RELEASE / recipe.FIXTURE):
        raise ValueError("The synthetic model catalog cannot qualify a live runtime")
    expected = {
        **recipe.describe(), **recipe.sources(), "status": "passed", "catalog_kind": "operator",
        "build_passed": True, "version_output": f"codex-cli {recipe.UPSTREAM_VERSION}",
        "upstream_cargo_lock_sha256": recipe.UPSTREAM_LOCK_SHA256,
        "effective_cargo_lock_sha256": recipe.EFFECTIVE_LOCK_SHA256,
        "cargo_lock_sha256": recipe.EFFECTIVE_LOCK_SHA256,
        "source_files": {name: recipe.sha256(recipe.ROOT / name) for name in recipe.SOURCE_FILES},
        "license_files": recipe.attribution(runtime), "ultra_catalog_sha256": catalog_digest,
        "helper_catalog_sha256": catalog_digest,
    }
    for field, value in expected.items():
        if not same(receipt.get(field), value):
            raise ValueError(f"Runtime identity does not match this release and catalog: {field}")
    if (not isinstance(receipt.get("source_ref"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", receipt["source_ref"])):
        raise ValueError("Missing Apeiros source commit")
    for field, file, name, count in (
        ("regression", recipe.REGRESSION_FILE, recipe.REGRESSION, 1),
        ("cancellation_regression", recipe.CANCELLATION_REGRESSION_FILE,
         recipe.CANCELLATION_REGRESSION, recipe.CANCELLATION_CASE_COUNT),
        ("managed_regression", recipe.MANAGED_REGRESSION_FILE, recipe.MANAGED_REGRESSION, recipe.MANAGED_CASE_COUNT),
        ("ultra_regression", recipe.ULTRA_REGRESSION_FILE, recipe.ULTRA_REGRESSION, recipe.ULTRA_CASE_COUNT),
        ("helper_regression", recipe.HELPER_REGRESSION_FILE, recipe.HELPER_REGRESSION, recipe.HELPER_CASE_COUNT),
    ):
        summary = {"name": name, "passed": count, "failed": 0, "ignored": 0}
        if (not same(receipt.get(field), summary)
                or receipt.get(field + "_file_sha256") != recipe.sha256(recipe.ROOT / file)
                or not isinstance(receipt.get(field + "_result_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", receipt[field + "_result_sha256"])):
            raise ValueError(f"Missing completed check or changed verifier: {field}")
    binaries = {}
    for name in recipe.BINARY_NAMES:
        binary = runtime / name
        if not os.access(binary, os.X_OK):
            raise ValueError(f"Missing execute permission: {name}")
        digest = recipe.sha256(binary)
        if name == "codex-code-mode-host" and digest != recipe.COMPANION_SHA256:
            raise ValueError("Incorrect official companion")
        binaries[name] = {"sha256": digest, "size_bytes": binary.stat().st_size,
                          "origin": "patched-source-build" if name == "codex" else "official-npm-platform"}
    if not same(receipt.get("binaries"), binaries):
        raise ValueError("Executable identities differ from the selected build")
    return {"status": "verified", "runtime": str(runtime), "catalog_sha256": catalog_digest,
            "identity_sha256": identity, "source_ref": receipt["source_ref"], "binaries": binaries,
            "version": recipe.UPSTREAM_VERSION, "upstream_commit": recipe.UPSTREAM_COMMIT}


def install_runtime(source: Path, destination: Path, expected_identity_sha256: str | None = None) -> dict:
    source, destination = ordinary_directory(source), ordinary_directory(destination)
    if any(destination.iterdir()):
        raise ValueError("Choose an empty runtime directory. Existing installations are never replaced")
    verified = verify_runtime(source, expected_identity_sha256)
    # Copy the identity last. A partial copy cannot look ready to the Host.
    for name in (*recipe.BINARY_NAMES, *recipe.UPSTREAM_FILES, "runtime-identity.json"):
        with (source / name).open("rb") as src, (destination / name).open("xb") as out:
            shutil.copyfileobj(src, out)
            os.fchmod(out.fileno(), 0o755 if name in recipe.BINARY_NAMES else 0o644)
    return verify_runtime(destination, verified["identity_sha256"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    verify = modes.add_parser("verify", help="Verify source, catalog, checks, notices and executable identities")
    verify.add_argument("--runtime", required=True, type=Path)
    install = modes.add_parser("install", help="Verify and copy five files to an empty directory, then verify the copy")
    install.add_argument("--source", required=True, type=Path)
    install.add_argument("--destination", required=True, type=Path)
    for command in (verify, install):
        command.add_argument("--identity-sha256", help="SHA256 of runtime-identity.json from a trusted independent channel")
    args = parser.parse_args()
    if args.mode == "verify":
        result = verify_runtime(args.runtime, args.identity_sha256)
    else:
        result = install_runtime(args.source, args.destination, args.identity_sha256)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
