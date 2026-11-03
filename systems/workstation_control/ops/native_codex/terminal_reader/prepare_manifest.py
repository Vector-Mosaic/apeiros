"""Prepare the fixed native terminal reader in a new staging build directory.

This copies source and a lockfile; it never invokes Cargo or changes the native
workspace. Python is the existing native build recipe's preparation boundary;
the reader itself is Rust and uses the native rollout decoder.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tomllib


NATIVE_VERSION = "0.153.4"
NATIVE_COMMIT = "3d2ee51ca2d5db578f328aa75e20aa22c0197c9a"
LOCK_SHA256 = "a2cb91dfb2e8112bc81d05158fa00b9698e2df8cc1ae0547b5dc5606a44904d3"
# Exact patched source retained for the production native 0.153.4 reader.
# These are native input identities, not a claim to authenticate every transitive
# source file. The staging owner must retain the admitted native workspace.
NATIVE_FILES = {
    "Cargo.toml": "673bd2b14aad8194d5db7f86c99a6a06f214542c3a51d1551ee958cc228805db",
    "Cargo.lock": LOCK_SHA256,
    "rollout/Cargo.toml": "f01de658fcc48810495562069af132c828625bd8e6fa2b2c897c410c7b36b657",
    "protocol/Cargo.toml": "c6b7a7e413d69daedd7c50f79c80ae9fd366b70b49f1cb365bbe2baf7691aa2b",
    "rollout/src/lib.rs": "59941be1741e933771dec59469767eb2618d30b48c8644af6dd088c46de22e06",
    "rollout/src/seekable_reader.rs": "b5d2ca8ab1b6f1cb324a256216a837d191bb69e04937d61755eba0f3a6e3e8ae",
    "rollout/src/compression.rs": "81ba47697fe40f49d003295515479c918d1cde2de0a4d12ae1483d693781b2f4",
    "rollout/src/metadata.rs": "65bd5009c32485213fa601996e1072acad33a9b8f9652ef5f0aa66f1169e3140",
    "protocol/src/models.rs": "22c4496e666cb3078abb8f82ce623c21695bd639cf38f7a33f93fb6d8d280190",
    "protocol/src/protocol.rs": "3882ad06c5a6312e5ed80d8870c473b6c18d14f2352ff6774d146813db39f20b",
    "code-mode-protocol/src/runtime.rs": "a64d60e9e7d2c1812ace64825d4009f12d1d4ef572c5ba04602acc44658e1094",
    "code-mode-runtime/src/service.rs": "c598800fa2b41fe53894ccbe29236d44c7752dbfecbe256efbbcaff4b0ba64d5",
    "history/src/lib.rs": "3c6d74137a5eb8bd7920e8be839d1ffdd68f4a52a795e2a5de092e3c5ff917c5",
    "history/src/rollout_payload.rs": "6ebd53779630f3170678c8a92f9c100870e315f9c12b79be35b031fa9d7f2289",
    "core/src/tools/code_mode/mod.rs": "be419aef3b8100ec9cd59bb3706ee55e3c28facadb13eb25e68fc87b0c300eba",
    "core/src/tools/code_mode/execute_handler.rs": "ad4b847f4ef439400df2db66f96ff840b9122fc0007b03afcc002268e976637c",
    "core/src/tools/code_mode/wait_handler.rs": "64e9cfc4b6531a4d2b3a0f3d018c8bb32fb8bb910aac48495b927304a4176ac9",
    "core/src/session/turn.rs": "34e1477f1e8bbb7d52b7458a196ebaf39c466ca0903569f8b1542fa888275fe3",
    "core/src/tools/executed_tool_calls.rs": "62f29dfc07355ac04a91e34c3a13f1426746d9c2ff0bb55c322ec74a57a547f1",
}
INPUT_LIMIT = 8 * 1024 * 1024


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def physical(path: Path, *, directory: bool) -> Path:
    """Reject links/reparse points in every existing component."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Input and destination paths must be absolute without '..'")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("A selected path contains a link or reparse point")
    info = path.stat()
    correct = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not correct or path.resolve(strict=True) != path:
        raise ValueError("Selected path has an unexpected physical type or identity")
    return path


def read_source(path: Path, expected: str | None = None) -> bytes:
    physical(path, directory=False)
    with path.open("rb") as stream:
        raw = stream.read(INPUT_LIMIT + 1)
    if len(raw) > INPUT_LIMIT:
        raise ValueError("A selected source input exceeds the preparation bound")
    if expected is not None and digest(raw) != expected:
        raise ValueError("Pinned native source differs: " + path.name)
    return raw


def patch_tables(raw: bytes) -> bytes:
    """Copy the authenticated native suffix exactly, including both patch tables."""
    source = raw.decode("utf-8")
    parsed = tomllib.loads(source)
    if parsed["workspace"]["package"]["version"] != NATIVE_VERSION:
        raise ValueError("Native workspace version differs")
    patches = parsed.get("patch", {})
    if set(patches) != {"crates-io", "ssh://git@github.com/openai-oss-forks/tungstenite-rs.git"}:
        raise ValueError("Native patch table set differs")
    for entries in patches.values():
        for entry in entries.values():
            if (not isinstance(entry, dict) or set(entry) != {"git", "rev"}
                    or not isinstance(entry["git"], str)
                    or not entry["git"].startswith("https://")
                    or not isinstance(entry["rev"], str)
                    or re.fullmatch(r"[0-9a-f]{40}", entry["rev"]) is None):
                raise ValueError("Native patch is not a fixed HTTPS Git revision")
    match = re.search(rb"(?m)^\[patch(?:\.|\])", raw)
    if match is None:
        raise ValueError("Native patch suffix is absent")
    suffix = raw[match.start():]
    # The pinned source ends in its patch tables. Do not silently copy future
    # unrelated profile/workspace tables or resolve relative path patches.
    if tomllib.loads(suffix.decode("utf-8")) != {"patch": patches}:
        raise ValueError("Native patch suffix contains unrelated tables")
    return suffix


def write_new(path: Path, raw: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def prepare(native: Path, destination: Path) -> dict:
    native = physical(native, directory=True)
    source = physical(Path(__file__).absolute().parent, directory=True)
    if not destination.is_absolute() or ".." in destination.parts:
        raise ValueError("Build directory must be an absolute new path without '..'")
    physical(destination.parent, directory=True)
    if os.path.lexists(destination):
        raise ValueError("Build directory already exists; inspect its original preparation")
    for protected in (native, source):
        if (destination == protected or protected in destination.parents
                or destination in protected.parents):
            raise ValueError("Build directory must be disjoint from native and reader source")
    inputs = {name: read_source(native / name, expected) for name, expected in NATIVE_FILES.items()}
    main = read_source(source / "src/main.rs")
    tests = read_source(source / "src/tests.rs")
    template = read_source(source / "Cargo.toml.in")
    recipe = read_source(Path(__file__).absolute())
    patches = patch_tables(inputs["Cargo.toml"])
    substitutions = {
        b"@CODEX_ROLLOUT_PATH@": json.dumps(str(native / "rollout"), ensure_ascii=False).encode("utf-8"),
        b"@CODEX_PROTOCOL_PATH@": json.dumps(str(native / "protocol"), ensure_ascii=False).encode("utf-8"),
        b"@NATIVE_PATCH_TABLES@": patches,
    }
    manifest = template
    for token, value in substitutions.items():
        if manifest.count(token) != 1:
            raise ValueError("Manifest template has an unexpected substitution")
        manifest = manifest.replace(token, value)
    tomllib.loads(manifest.decode("utf-8"))
    receipt = {
        "schema": "rh-native-terminal-reader-preparation.v1",
        "status": "prepared",
        "native_version": NATIVE_VERSION,
        "native_upstream_commit": NATIVE_COMMIT,
        "native_workspace": str(native),
        "build_directory": str(destination),
        "native_input_sha256": NATIVE_FILES,
        "reader_source_sha256": digest(main),
        "reader_tests_sha256": digest(tests),
        "manifest_template_sha256": digest(template),
        "preparation_recipe_sha256": digest(recipe),
        "native_patch_suffix_sha256": digest(patches),
        "generated_manifest_sha256": digest(manifest),
        "initial_lock_sha256": digest(inputs["Cargo.lock"]),
        "offline_resolution_required": True,
        "build_or_qualification_performed": False,
    }
    # All input checks precede creation. A partial new directory is retained on
    # failure, never overwritten or treated as a completed preparation.
    destination.mkdir(mode=0o700)
    (destination / "src").mkdir(mode=0o700)
    write_new(destination / "src/main.rs", main)
    write_new(destination / "src/tests.rs", tests)
    write_new(destination / "Cargo.toml", manifest)
    write_new(destination / "Cargo.lock", inputs["Cargo.lock"])
    write_new(destination / "prepare.json", (json.dumps(receipt, indent=2) + "\n").encode("utf-8"))
    return receipt


def usage() -> dict:
    return {
        "tool": "rh-native-terminal-reader-preparation",
        "purpose": "Prepare only the fixed native 0.153.4 terminal reader build inputs",
        "safe_first_call": "python prepare_manifest.py usage --format json",
        "commands": {
            "usage": "Show this contract without reading native inputs or creating files",
            "prepare": "Verify fixed native inputs and create a new private build directory",
        },
        "prepare_syntax": "prepare --native-workspace ABSOLUTE_CODEX_RS --build-dir ABSOLUTE_NEW_DIRECTORY [--format text|json]",
        "conditions": ["Python 3.11+", "Existing physical parent for a nonexistent build directory",
                       "Exact retained patched native workspace; no arbitrary revision override",
                       "Build and qualification remain owned by RH staging"],
        "effects": {"reads": "Selected native source/lock and colocated reader source/template",
                    "writes": "Only the new build directory; no Cargo/network/runtime launch",
                    "native_workspace": "Unchanged"},
        "results": "prepared means copied inputs only; offline lock resolution and qualification remain due",
        "failure_recovery": "A partial destination is retained; inspect it before choosing fresh work. No overwrite or cleanup is implicit.",
        "native_version": NATIVE_VERSION,
        "native_input_sha256": NATIVE_FILES,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("usage", "prepare"), nargs="?", default="usage")
    parser.add_argument("--native-workspace", type=Path, help="Exact native codex-rs workspace; read only")
    parser.add_argument("--build-dir", type=Path, help="New disjoint directory whose physical parent already exists")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args()
    if args.command == "usage":
        if args.native_workspace is not None or args.build_dir is not None:
            parser.error("usage accepts no preparation paths")
        result = usage()
    else:
        if args.native_workspace is None or args.build_dir is None:
            parser.error("prepare requires --native-workspace and --build-dir")
        try:
            result = prepare(args.native_workspace, args.build_dir)
        except (OSError, ValueError, KeyError, UnicodeError) as error:
            result = {"status": "failed", "error": str(error), "build_or_qualification_performed": False}
            print(json.dumps(result, indent=2) if args.format == "json" else "Preparation failed: " + str(error))
            return 1
    if args.format == "json":
        print(json.dumps(result, indent=2))
    elif args.command == "usage":
        print(result["purpose"])
        print(result["safe_first_call"])
        print(result["prepare_syntax"])
        for key in ("conditions", "effects", "results", "failure_recovery"):
            print(f"{key}: {json.dumps(result[key])}")
    else:
        print(f"Prepared {result['build_directory']}; offline resolution and qualification remain due.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
