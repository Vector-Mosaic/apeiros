"""Assemble a local Host tree from clean Git sources and explicit build products.

Run unprivileged in the original build checkout. No credentials are inputs.
Keep the result private. It includes the operator's model catalog and runtime.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[5]
WC = Path("systems/workstation_control")
HOST = WC / "services/rh-mission-host"
TYPESCRIPT = {HOST, *(WC / "packages" / name for name in (
    "codex-thread-core", "codex-remote-core", "antigravity-acp-core",
))}
ROLES = ("fallback", "rh_helper", "rh_historical", "rh_investigation",
         "rh_researcher", "rh_restricted_review", "rh_role1")
EXECUTABLES = {HOST / "runtime" / name for name in ("codex", "codex-code-mode-host")}
CORE_INPUTS = {
    Path(".vector-mosaic-rh-mission-release.json"),
    Path(".vector-mosaic-bsd-mission-model-projection.json"),
    Path(".vector-mosaic-collatz-mission-model-projection.json"),
    Path(".vector-mosaic-rh-native-runtime.json"),
    Path("native/librh_index_engine_prototype.so"),
    Path("native/index-check.json"),
}


def source_for(path: Path) -> Path:
    return ROOT / ".apeiros-build/host" / path if path in CORE_INPUTS else ROOT / path


def require(test: object, why: str) -> None:
    if not test:
        raise ValueError(why)


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "--no-replace-objects", "-C", ROOT, *args])


def inventory(commit: str) -> dict[Path, tuple[str | None, bool]]:
    """List committed blobs and the exact products used by the four runtime consumers."""
    files = {}
    for entry in git("ls-tree", "-rz", commit).split(b"\0"):
        if not entry:
            continue
        kind, filename = entry.split(b"\t", 1)
        mode, marker, digest = kind.decode("ascii").split()
        require(mode in ("100644", "100755") and marker == "blob", "Only regular source files are supported")
        path = Path(filename.decode("utf-8"))
        require(not path.is_absolute() and ".." not in path.parts and ".git" not in path.parts,
                "Unsafe source path")
        files[path] = (digest, mode == "100755")
    generated = {
        *CORE_INPUTS, HOST / "assets/codex-model-catalog.0.177.4.json",
        HOST / "assets/model-runtime-profile.v2.json", *EXECUTABLES,
        *(HOST / "runtime" / name for name in ("LICENSE", "NOTICE", "runtime-identity.json")),
        *(HOST / "dist/agent-roles" / prefix / (role + ".toml")
          for prefix in ("", "birch_swinnerton_dyer", "collatz") for role in ROLES),
    }
    for path in files:
        if (path.parent.name == "src" and path.parent.parent in TYPESCRIPT and path.suffix == ".ts"
                and not path.name.endswith((".test.ts", ".fixture.ts", ".d.ts"))):
            generated.add(path.parent.parent / "dist" / path.with_suffix(".js").name)
    require(not files.keys() & generated, "Generated runtime products cannot be tracked")
    files.update({path: (None, path in EXECUTABLES) for path in generated})
    return files


def assemble(output: Path) -> dict:
    require(sys.platform == "linux" and os.geteuid() != 0, "Use an unprivileged Linux build user")
    require(ROOT.is_dir() and (ROOT / ".git").exists(), "Run in a Git checkout")
    commit = git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    require(re.fullmatch(r"[0-9a-f]{40}", commit), "A full SHA-1 commit name is required")
    require(not git("status", "--porcelain=v1", "-uall"), "Review git status and start from clean sources")
    require(output.is_absolute() and output.name == commit and output.resolve() == output
            and ROOT not in output.parents and not output.exists(), "Use a new absolute directory named for HEAD outside the checkout")
    parent = output.parent.stat()
    require(parent.st_uid == os.geteuid() and parent.st_mode & 0o077 == 0,
            "The package parent must be owned by the builder and private (0700)")
    files = inventory(commit)
    for path in files:
        src = source_for(path)
        require(src.is_file() and src.resolve() == src and stat.S_ISREG(src.lstat().st_mode),
                f"Missing or redirected release input {path}")
    release = json.loads(source_for(Path(".vector-mosaic-rh-mission-release.json")).read_bytes())
    require(release["release_sha"] == commit, "Prepare the current Core checkout first")
    subprocess.run([sys.executable, "-IB", ROOT / WC / "ops/native_codex/install_runtime.py",
                    "verify", "--runtime", ROOT / HOST / "runtime"], stdout=subprocess.DEVNULL, check=True)
    os.umask(0o077)
    output.mkdir()
    digest = hashlib.sha256()
    for path, (blob, executable) in sorted(files.items()):
        src, dest = source_for(path), output / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        with src.open("rb") as reader, dest.open("xb") as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
        if blob is not None:
            actual = git("hash-object", "--no-filters", str(dest)).decode().strip()
            require(actual == blob, f"Tracked bytes differ from the commit at {path}")
        dest.chmod(0o500 if executable else 0o400)
        with dest.open("rb") as reader:
            digest.update(hashlib.file_digest(reader, "sha256").digest())
        digest.update(os.fsencode(path) + b"\0" + bytes([executable]))
    require(git("rev-parse", "HEAD").decode().strip() == commit and not git("status", "--porcelain=v1", "-uall"),
            "Checkout changed during assembly")
    return {"status": "assembled", "commit": commit, "tree_sha256": digest.hexdigest(),
            "files": len(files), "distribution": "private local installation only"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path,
                        help="New /private/path/<full-git-commit> outside the source checkout")
    args = parser.parse_args()
    try:
        print(json.dumps(assemble(args.output)))
        return 0
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        print(f"Assembly failed. Do not install a partial directory. {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
