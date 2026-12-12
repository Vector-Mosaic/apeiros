"""Prepare an uninstalled, same-profile native test fixture on RH staging.

Run unprivileged with the candidate research_core package on PYTHONPATH. Pass
one --incumbent per exact installed v4 writer to test. The first supplies the
original construction and v3 predecessor identities, profiles and optional
frozen owner census. No older writer grants are inherited. The operator owns
the selection and preceding qualification evidence. Hashing that evidence
does not warrant a production compatibility claim.

Output is a fresh private directory containing <source-ref>/native and the
matching descriptor. As the staging operator, separately verify and install
those files in a fresh root-owned, read-only test directory named <source-ref>.
Run test_native_same_profile_save against each specified incumbent. Never
modify a sealed release or select this test fixture as a service release.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
from tempfile import TemporaryDirectory

from research_core import native_store as native, release_native_runtime as runtime
from research_core.json_support import canonical_json_bytes, loads_strict_json_object


def _digest(path):
    if not stat.S_ISREG(path.lstat().st_mode) or not path.stat().st_size:
        raise ValueError("expected a nonempty ordinary fixture input")
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _incumbent(root):
    with runtime.release_native_environment(root):
        binding = native._INSTALLED_RUNTIME_COMPATIBILITY.get()
        if type(binding) is not native.InstalledPostingSegmentUpgrade:
            raise ValueError("incumbent requires an installed v4 native descriptor")
        profile = asdict(binding)
        digest = profile.pop("runtime_native_sha256")
        profile.pop("qualification_sha256")
        profile.pop("v4_genesis_producer_sha256s")
        descriptor = loads_strict_json_object((root / runtime.BINDING_NAME).read_bytes())
        pin = os.environ.get(runtime._OWNER_ENV[1])
        if runtime._OWNER_PIN in descriptor and (not pin or descriptor[runtime._OWNER_PIN] != pin):
            raise ValueError("incumbent owner census pin is malformed")
        return profile, digest, pin


def prepare(args):
    if socket.gethostname().split(".")[0] != "staging.example.invalid" or os.geteuid() == 0:
        raise ValueError("prepare this fixture as an unprivileged RH staging user")
    if any(key in os.environ for key in (*runtime._LIBRARY_ENV, *runtime._ADMISSION_ENV)):
        raise ValueError("clear ambient native library and compatibility overrides first")
    if not re.fullmatch("[0-9a-f]{40}", args.source_ref):
        raise ValueError("expected the exact admitted candidate source SHA")
    profile, first, pin = _incumbent(args.incumbent[0])
    origins = {first}
    for release in args.incumbent[1:]:
        other, digest, _ = _incumbent(release)
        if other != profile or digest in origins:
            raise ValueError("additional incumbent must be distinct and share the same original lineage")
        origins.add(digest)
    evidence = _digest(args.qualification)
    compatibility = {
        **profile, "mode": native.INSTALLED_SEGMENT_COMPATIBLE_MODE,
        "qualification_sha256": evidence, "v4_genesis_producer_sha256s": sorted(origins),
    }
    native.validate_installed_compatibility(compatibility, runtime_native_sha256=args.candidate_sha256)
    descriptor = {
        "schema": runtime.POSTING_SEGMENT_SCHEMA, "release_sha": args.source_ref,
        "library": runtime.LIBRARY_NAME, "library_sha256": args.candidate_sha256,
        "qualification_sha256": evidence, "compatibility": compatibility,
    }
    if pin:
        descriptor[runtime._OWNER_PIN] = pin
    if _digest(args.candidate_library) != args.candidate_sha256:
        raise ValueError("candidate library differs from its selected pin")
    if args.out.parent.resolve(strict=True) != args.out.parent or os.path.lexists(args.out):
        raise ValueError("choose a fresh absolute output directory in private test scratch")
    with TemporaryDirectory(dir=args.out.parent) as tmp:
        release = Path(tmp) / args.source_ref
        library = release / runtime.LIBRARY_NAME
        library.parent.mkdir(parents=True)
        shutil.copyfile(args.candidate_library, library)
        library.chmod(0o444)
        native.admitted_library(binding=(str(library), args.candidate_sha256))
        if pin:
            original = args.incumbent[0] / runtime.FROZEN_OWNER_SET_NAME
            native._admission_custody(original, kind="frozen owner census")
            if original.stat().st_mode & 0o222 or _digest(original) != pin:
                raise ValueError("selected census does not match the sealed incumbent")
            census = release / runtime.FROZEN_OWNER_SET_NAME
            shutil.copyfile(original, census)
            census.chmod(0o400)
            if _digest(census) != pin:
                raise ValueError("copied census differs from the selected pin")
        binding = release / runtime.BINDING_NAME
        binding.write_bytes(canonical_json_bytes(descriptor))
        binding.chmod(0o444)
        args.out.mkdir(mode=0o700)
        release.rename(args.out / args.source_ref)
    return {
        "fixture": str(args.out / args.source_ref), "installed": False,
        "descriptor_sha256": _digest(args.out / args.source_ref / runtime.BINDING_NAME),
        "descriptor": descriptor,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--incumbent", type=Path, action="append", required=True, help="canonical installed release root")
    parser.add_argument("--candidate-library", type=Path, required=True, help="ordinary file from staged build")
    parser.add_argument("--candidate-sha256", required=True, help="SHA-256 of that binary")
    parser.add_argument("--source-ref", required=True, help="admitted 40-hex source revision")
    parser.add_argument("--qualification", type=Path, required=True, help="preceding native qualification evidence file")
    parser.add_argument("--out", type=Path, required=True, help="fresh absolute path under private test scratch")
    print(json.dumps(prepare(parser.parse_args()), sort_keys=True))
