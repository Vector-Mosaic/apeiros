# The research runtime

The Mission Host supplies research tools to Codex. A fresh researcher or nested
helper must receive those tools too, even when it starts with its own instructions
and no parent conversation. This release uses a small patch to **Codex 0.153.4**
to preserve that dynamic-tool catalog across native child creation. The Host
continues to decide which caller may perform each operation. Inheriting a tool
description does not grant executive permissions or copy conversation history.

The supported native dependency is **Linux x86_64 GNU**. It includes the patched
`codex` executable and the unchanged official `codex-code-mode-host` companion.
Do not substitute a globally installed Codex or another executable that happens
to print `codex-cli 0.153.4`: that version string does not identify this repair.
Windows and macOS native runtime builds are not supplied by this recipe.

## Install an existing verified runtime

Reuse the dependency when its source inputs and binary files have not changed.
An unrelated research-system update does not require another Rust build. Obtain
the following five files from your own completed build or a trusted builder:

```text
codex
codex-code-mode-host
runtime-identity.json
LICENSE
NOTICE
```

This repository contains the source recipe, not a bundled executable or a
download from the author's running research installation. The identity receipt
records the upstream commit, patch, lockfile correction, build configuration,
actual native regression result, and the digest of each executable. When someone
else provides an artifact, obtain the SHA256 of `runtime-identity.json` through
the builder's trusted release channel and pass `--identity-sha256`. Hashes in a
self-supplied receipt alone do not establish who built it.

From the repository root, with Python 3.11 or newer:

```bash
# Read-only; no executable is launched and no network request is made.
python3 ops/native-codex/install_runtime.py verify \
  --runtime /absolute/path/to/selected-native-runtime \
  --identity-sha256 YOUR_TRUSTED_RECEIPT_SHA256

# This destination must be empty. Existing runtimes are never overwritten.
mkdir -p services/rh-mission-host/runtime
python3 ops/native-codex/install_runtime.py install \
  --source /absolute/path/to/selected-native-runtime \
  --destination "$PWD/services/rh-mission-host/runtime" \
  --identity-sha256 YOUR_TRUSTED_RECEIPT_SHA256
```

Omit `--identity-sha256` for a build you just produced and control yourself.
The installer checks the supported input identity and actual file bytes in either
case. It copies only the five listed files, preserves upstream attribution, and
checks the copied bytes again. It does not touch accounts, research databases,
system services or any other installation. Keep this runtime directory out of Git.

The Mission Host uses this release-local `runtime/codex`; its configuration also
validates the receipt. Use the explicit path when selecting the CLI for setup:
`services/rh-mission-host/runtime/codex`. Your Codex authentication and research
runtime home are separate, user-owned configuration; they are never part of this
dependency package. See [the main setup instructions](../README.md).

## Reproduce the dependency from source

This is an optional source-build route. It can take hours and substantial RAM,
disk space and linker headroom. Prefer the verified artifact route above when
one already exists. Use a dedicated Linux build machine and workspace with no
active research data. The recipe never installs system packages, allocates swap,
restarts services or selects a private machine.

The selected inputs are:

| Input | Selection |
| --- | --- |
| Upstream | `https://github.com/openai/codex.git` |
| Commit | `3d2ee51ca2d5db578f328aa75e20aa22c0197c9a` |
| Version / Rust | Codex `0.153.4` / Rust `1.95.0` |
| Target / profile | `x86_64-unknown-linux-gnu` / release, upstream ThinLTO, stripped symbols |
| Compilation | One Cargo job, `lld`, `--locked --offline` |
| Patch | [`inherit_dynamic_tools.patch`](../ops/native-codex/inherit_dynamic_tools.patch) |
| Companion | Official `@openai/codex@0.153.4-linux-x64`, SHA512-pinned archive |

The upstream release left 149 local/path package versions at `0.0.0` in
`Cargo.lock` after changing the workspace version to `0.153.4`. The recipe corrects
only those version lines, under fixed original and resulting lockfile hashes.
External package selections, revisions and checksums remain unchanged. This is
separate from the two-file dynamic-tool patch; it is not a dependency update.

The build machine needs Python 3.11+, Git, rustup, a C/C++ build toolchain,
`pkg-config`, OpenSSL development headers and `lld`. The qualified environment was
Ubuntu; other GNU/Linux environments must supply compatible libraries and qualify
their resulting runtime. System packages and resource limits are the operator's
responsibility. The recipe installs Rust and Cargo dependencies only inside the
chosen workspace.

Inspect the fixed recipe without starting any work:

```bash
python3 ops/native-codex/build_recipe.py --describe
```

Then prepare a committed source checkout and two existing empty directories.
Use the same checkout, commit and workspace for every phase:

```bash
SOURCE_REF=$(git rev-parse HEAD)
BUILD_ROOT=/absolute/path/to/dedicated-native-build
NATIVE_OUTPUT=/absolute/path/to/empty-native-output
mkdir -p "$BUILD_ROOT" "$NATIVE_OUTPUT"

# Network-enabled dependency preparation; no compilation or model call.
python3 ops/native-codex/build_recipe.py --prepare-dependencies \
  --source-ref "$SOURCE_REF" --work-root "$BUILD_ROOT"

# Compilation uses the prepared lockfile and dependencies without Cargo network.
python3 ops/native-codex/build_recipe.py --build \
  --source-ref "$SOURCE_REF" --work-root "$BUILD_ROOT"

# A local mock exercises the actual binary, then assembles the five-file output.
python3 ops/native-codex/build_recipe.py --check \
  --source-ref "$SOURCE_REF" --work-root "$BUILD_ROOT" \
  --runtime-destination "$NATIVE_OUTPUT"
```

`--offline` constrains Cargo dependency resolution. If your environment requires
network confinement for compilation, enforce it outside the recipe; the script
does not claim to create an OS network sandbox. The native check uses isolated
temporary homes and a loopback mock Responses server. It creates a fresh custom
role child and depth-two helper, checks inherited tools and real callbacks on the
same connection, and verifies role/parent identities and absence of copied parent
history. It makes no real model call and uses no existing account. That result
establishes tool delivery, not research quality.

`build.log` retains command and compiler progress; `result.json` records the phase
and outcome. `native-regression.json` is the actual check result. Only a passing
check produces an installable identity receipt. The source recipe preserves
upstream `LICENSE` and `NOTICE` in its output.

## Interruption and reuse

The build recipe holds a workspace lock. Do not change source or start another
operation in that workspace while a phase is active. Send **SIGINT or SIGTERM to
the recipe process** to request stopping its owned subprocess group. Keep the
workspace and inspect `result.json` and `build.log`. An interrupted or failed
compilation can be explicitly resumed after diagnosing the cause:

```bash
python3 ops/native-codex/build_recipe.py --build --resume-build \
  --source-ref "$SOURCE_REF" --work-root "$BUILD_ROOT"
```

Cargo reuses completed compilation units. An in-progress compilation or link can
have to run again; this is not a checkpoint inside the linker. Before planning a
long build, establish practical capacity, visible progress, stopping behavior and
the maximum repeated work on the selected build environment. The standalone
signal/resume wrapper has not been separately qualified by a new full native
build; the refresh reuses an existing qualified dependency instead. Dependency
preparation and a failed native check are not silently retried. Preserve their
logs, inspect the failure, and make an explicit recovery decision.

After successful installation, retain the five-file runtime and its trusted
receipt. Disposable compiler/source caches can be removed once no operation
depends on them. Do not delete an interrupted build if you still intend to resume
it. There is no cache daemon, automatic replacement or service activation here.

## Licensing and eventual retirement

This project's MIT license covers its own code. Codex is a separate upstream
dependency under its upstream license; redistribute its **Apache-2.0 LICENSE and
NOTICE** with the runtime. The source patch records our modification, and the
identity receipt distinguishes the patched CLI from the unchanged companion.
Do not represent this executable as an unmodified official Codex release.

When a deliberately selected official successor provides equivalent fresh-child
and nested-helper tool delivery, qualify that behavior with the Host and retire
this patch and dependency pin together. Do not silently substitute the latest
CLI during setup.
