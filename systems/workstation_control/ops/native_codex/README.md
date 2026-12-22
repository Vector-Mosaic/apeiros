# Native Codex runtime

The Mission Host starts a Codex App Server for each managed participant. A child
or helper needs to discover its parent's tools, while the Host still decides
which calls that child may make. A pause needs to stop model requests and tool
effects without losing the parent's work or leaving shell commands behind. The
seven patches in this directory implement those behaviors for a specific
upstream release.

Use the [repository walkthrough](../../../../README.md) to try the system
without a model account or a native build. Follow this guide to reproduce the
research runtime. The package includes source and checks. The build downloads
upstream dependencies. Model access, account permissions and usage costs belong
to the operator.

## Build from source

Use a dedicated, unprivileged Linux x86-64 GNU build account with a clean home,
no credentials and enough space for Rust, Cargo caches, compiler output and
test fixtures. The release build uses ThinLTO. Allow substantial RAM and disk
space, especially at link time. Build time depends on the machine and can run
to hours. Keep logs and the work directory private. Test directories can
contain local paths, worker traces and your imported model metadata.

Prerequisites include Python 3.11+, Node 20+, Git, rustup, a C/C++ toolchain,
CMake, Make, `pkg-config`, OpenSSL development headers, `ld.lld`, `ldd`, and
a Linux environment supporting user namespaces, bubblewrap, PTYs and
`/proc`. Use a filesystem allowing execution. This recipe targets
`x86_64-unknown-linux-gnu`. Keep the executable paths and environment the same
across preparation and compilation.

From the root of a checked-out, trusted release, run this in Bash. For an
authenticated source archive, set `ref` to the archive's published 40-character
Apeiros Git commit. The recipe records the supplied identifier and binds its
actual input files separately.

```bash
set -eu
umask 077
repo=$(pwd -P)
ref=$(git rev-parse HEAD)
tools="$repo/systems/workstation_control/ops/native_codex"
host="$repo/systems/workstation_control/services/rh-mission-host"
work=$(mktemp -d "$HOME/apeiros-codex.XXXXXXXX")
printf 'Save this work directory for later phases: %s\n' "$work"

# Use the same trusted executable search path for every phase.
clean=(/usr/bin/env -i "PATH=$PATH" LANG=C.UTF-8 TZ=UTC)
recipe="$tools/build_recipe.py"
args=(--work-root "$work" --source-ref "$ref")
python3 -IB "$recipe" --describe
"${clean[@]}" python3 -IB "$recipe" --prepare-dependencies "${args[@]}"
```

This first phase accesses public Git, Cargo, rustup and npm servers, uses
private toolchain and dependency directories, applies the seven patches in
order and checks both lockfile digests. Cargo selects its parallelism. If the
machine needs a different job count to fit memory, set `--build-jobs N` at
preparation. The later build uses that choice.

Run compilation and checks inside a network namespace with only loopback
available. The driver checks the interface list. The operator provides actual
isolation, including separation from any mounted service sockets or credentials.
Here is one Linux systemd example. Run it as the same ordinary user. The user
service manager needs permission to create a private network namespace. If that
is unavailable, have the machine administrator provide an isolated environment
with the same directories and unprivileged user.

```bash
isolated=(systemd-run --user --wait --pipe --collect --quiet
          --property=PrivateNetwork=yes --property=PrivateTmp=yes)
"${isolated[@]}" "${clean[@]}" python3 -IB "$recipe" --build "${args[@]}"
"${isolated[@]}" "${clean[@]}" python3 -IB "$recipe" --check-fixture "${args[@]}"
```

On a machine where the system service manager supplies isolation, an
administrator can use the following launcher in place of the `isolated` array
above. Define it from the unprivileged operator shell. Only the service
manager runs with elevated privileges. Its transient job runs as the builder.

```bash
isolated=(sudo systemd-run --wait --pipe --collect --quiet
          --uid="$(id -u)" --gid="$(id -g)" --working-directory="$repo"
          --property=PrivateNetwork=yes --property=PrivateTmp=yes --property=UMask=0077)
```

A successful synthetic run prints `fixture_passed`. The CLI and its actual
companion communicate with scripted providers on private loopback, without
model credentials. This tests tool inheritance, PTY and non-PTY cancellation,
managed input, pause controls, reasoning policy and helper lifecycle. The five
verifiers run 43 named cases, including 29 reasoning-policy cases and eight
helper cases with two policy variants each. Their original “RH staging”
labels refer to this isolated test environment. Inspect
the result path printed at the end for the checks and the five associated
regression files. A fixture run cannot produce an installable receipt.

For a runtime you plan to use with a provider, first
[import your own compatible model metadata](../../services/rh-mission-host/README.md#prepare-the-catalog).
Keep account files and sign-in outside the source and build directories. The
Host import command uses your model metadata cache. Do not give the build
process your login or account credentials. Keep the generated catalog private.

```bash
node "$host/scripts/import-model-catalog.mjs" --cache /absolute/path/to/models_cache.json
"${isolated[@]}" "${clean[@]}" python3 -IB "$recipe" --check "${args[@]}"
```

The final JSON gives the verified `runtime` directory for `--check`. The
same local tests run again against your actual imported metadata. A successful
local test establishes compatibility with the scripted behaviors only. The
provider controls availability, quotas and access to particular models.

## Verify and install

A runtime consists of exactly `codex`, `codex-code-mode-host`,
`runtime-identity.json`, `LICENSE` and `NOTICE`. Reuse a build when the source
inputs and imported catalog still match. On another machine, obtain the SHA256
of the identity file through a trusted channel independent of the runtime bytes
and supply `--identity-sha256 HEX` to both commands. Files and hashes supplied
by the same unknown party cannot establish a builder's identity.

```bash
runtime=/absolute/path/from/the/passing/check/native
python3 -IB "$tools/install_runtime.py" verify --runtime "$runtime"
mkdir "$host/runtime"
python3 -IB "$tools/install_runtime.py" install --source "$runtime" --destination "$host/runtime"
```

The installer checks the seven patch digests, verifier sources and result summaries,
catalog identity, upstream notices and both executable files. It never executes
those binaries. It requires an empty destination and verifies the copy. Keep
that directory out of version control. If installation stops midway, preserve
the error and examine the partial directory before choosing a fresh, empty
destination. The [Host guide](../../services/rh-mission-host/README.md) explains
its separate ownership, isolation and startup requirements. Installing the
files starts no service.

## Stop, inspect and resume

Inspect `$work/build.log`, `$work/result.json` and
`$work/build-progress.json`. The progress record includes observed Cargo
unit counts, fresh and reused artifacts, active units when reported, and
elapsed time. The result records the recipe PID during a build. To request
a clean stop, verify that PID still belongs to this invocation and send SIGINT
or SIGTERM to the Python recipe process. It signals the owned command group.
An interrupted compilation can repeat the active compilation or link step.
Completed valid Cargo artifacts can be reused.

After a clean stop or a settled Cargo error, verify that no processes from the
attempt remain and that `result.json` has `"phase": "build"` and
`"resumable": true`. Keep the exact source, work path, environment and toolchain.

```bash
"${isolated[@]}" "${clean[@]}" python3 -IB "$recipe" --resume-build "${args[@]}"
```

The workspace lock excludes concurrent invocations. A killed controller,
uncertain stop or failed preparation needs investigation and fresh preparation
in another directory. A failed check keeps its own diagnostics and leaves the
built pair intact. Fix the cause and repeat the check. Once a runtime is safely
installed and no build or recovery depends on the workspace, retire the private
scratch data according to your machine's retention policy.

## What changes upstream

| File | Main behavior |
| --- | --- |
| [inherit_dynamic_tools.patch](inherit_dynamic_tools.patch) | Fresh children inherit dynamic tools. Command cancellation and App Server shutdown clean up owned processes. |
| [managed_participant_control.patch](managed_participant_control.patch) | Managed control, participant identity and negotiated conditional `turn/start` (`compare_and_start_v1`) fence in-flight tools and model turns. |
| [ultra_effort_fail_closed.patch](ultra_effort_fail_closed.patch) | Require the selected reasoning policy and reject unsupported mappings. |
| [native_helper_lifecycle.patch](native_helper_lifecycle.patch) | Hold, interrupt and recover a parent and its helpers together, supporting thread-level `features.goals = false` under Apeiros Persistent turns. |
| [runtime_policy_input.patch](runtime_policy_input.patch) | Bind Host policy input to its intended role and preserve delivery identity. |
| [overload_recovery.patch](overload_recovery.patch) | Expose terminal `samplingFailure` evidence and preserve provider retry guidance and recovery behavior. |
| [inference_admission.patch](inference_admission.patch) | Admit model and compaction requests through the shared scheduler. |

Two additional scripts test event-driven waiting and provider recovery. Run
these optional checks with the same private loopback and built pair. Each
command needs fresh output paths. These checks are separate from the runtime
receipt.

```bash
extra=$(mktemp -d "$work/probes.XXXXXXXX")
probe=("${isolated[@]}" "${clean[@]}" python3 -IB)
binary=(--codex "$work/native/codex" --expected-version 0.177.4)
"${probe[@]}" "$tools/verify_event_driven_wait.py" "${binary[@]}" \
  --catalog "$host/test-fixtures/codex-model-catalog.0.177.4.json" \
  --work-root "$extra/events" --result "$extra/events.json"
"${probe[@]}" "$tools/verify_managed_goal_provider_recovery.py" "${binary[@]}" \
  --work-root "$extra/recovery" --result "$extra/recovery.json"
"${probe[@]}" "$tools/verify_managed_goal_provider_recovery.py" "${binary[@]}" \
  --case managed_inference_gate --case managed_compaction_gate \
  --work-root "$extra/admission" --result "$extra/admission.json"
```

## Dependency and notices

The recipe uses [OpenAI Codex 0.177.4](https://github.com/openai/codex/tree/50c90d2e9294930c2a5ee77eb106498f1e2a096e)
and Rust 1.99.1. The effective Cargo lock updates 180 workspace package versions
and references the already locked `sha2 0.10.9` dependency directly from Core.
The companion comes unchanged from the SHA512-pinned official
`@openai/codex@0.177.4-linux-x64` archive. The CLI includes the changes above.
The CLI retains its upstream release version, so a version string alone
cannot identify this build.

Codex and the upstream source context in these patches carry the upstream
[Apache 2.0 license](upstream/LICENSE) and [notice](upstream/NOTICE). Preserve
them with the modified distribution. Keep applicable third-party notices.
The native contract, upstream pin, checks and Host must be updated together
when selecting another upstream release.
