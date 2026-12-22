# Mission Host

The Host runs a Mission across separate native model sessions. The scientific
Store records the work. The Host starts and resumes participants, delivers role
instructions and tools, records pauses, and reconciles interrupted requests.
This checkout can open a **new BSD or Collatz experiment** with one operator's
own authorized account. It contains no account, live workspace or private service.

## Exercise the full lifecycle offline

Run from the Git checkout on x86-64 Linux. The integration uses Python 3.12+,
the native index, Node and pnpm. See [reproducing](../../../../docs/reproducing.md)
for prerequisites. Keep `TMPDIR` short, outside any Git project and writable
only by the user running these commands. Linux limits Unix socket path length.

```bash
set -euo pipefail
umask 077
host="$PWD/systems/workstation_control/services/rh-mission-host"
pnpm install --frozen-lockfile --ignore-scripts
pnpm build
pnpm test
python3 -IB tools/apeiros.py build
python3 -IB tools/apeiros.py run -- pnpm test:host
node "$host/dist/operate.js" --help
```

The test suite exercises the actual TypeScript Host, Python bridge, native
Store and operator socket. Scripted provider sessions make a pause, restart
and same-thread resume reproducible without signing in. The synthetic model
record in `test-fixtures` cannot be installed as a live profile. See also the
[native runtime checks](../../ops/native_codex/README.md#verify-and-install)
for the patched Codex binary and its code-mode companion.

## Decide whether to run a live experiment

A live run can consume substantial quota, compute, storage and money. The
scientific roles can launch research processes and more participants. Make
your own authorization, provider terms, environment isolation, resource
budget and supervision decisions **before** activation. Use a dedicated
machine or VM, a dedicated unprivileged Linux account, a private filesystem
and a trusted system Python and Node. Keep unrelated credentials and data
off that machine. Restrict egress to services you have approved and allow
the required local sandbox. Running an experiment on an ordinary personal
desktop can expose unrelated data to model-generated code.

This entrypoint implements solo operation with the pinned Codex 0.177.4
runtime and the `gpt-6.3-astra` profile at **Persistent** reasoning effort for
both participants and helpers, using Apeiros-owned turn continuation (native
Codex Goal scheduling is retired in v1.0.0). It does not configure account
pooling, VM administration, a second provider or external notifications. The
transport modules and tests retain other profile shapes to interpret historical
records. The matching model, policy, credentials and availability depend on the
operator's own account. If the provider cannot supply them, the offline
experiment still works.

## Prepare the catalog

Only follow the rest of this guide for an authorized live experiment.
Keep the builder separate from the account used by the running Host.
Use a fresh reviewed Git checkout. Complete the build steps above and the
[native build instructions](../../ops/native_codex/README.md#build-from-source).

Use a local `models_cache.json` created by your compatible signed-in Codex
client. Supply **only** that metadata file to the builder. Keep its contents
and the generated local catalog private. Never give the builder `auth.json`,
a Codex home or a credential. If you cannot obtain matching metadata, stop.

```bash
node "$host/scripts/import-model-catalog.mjs" --cache /absolute/private/path/to/models_cache.json
```

The importer reads one compatible model record and pins its hash in
`assets/model-runtime-profile.v2.json`. It rejects synthetic, incomplete and
ambiguous input and refuses to overwrite an existing assets directory. Run
it once, including if you are following the linked native instructions.
Continue with the real-metadata `--check` and the five-file verified
[local installation](../../ops/native_codex/README.md#verify-and-install)
into `"$host/runtime"`. The catalog and runtime must match the same checks.

## Assemble and seal a local installation

Use the original unprivileged build account. Stop all other writes to this
checkout. The following commands run the Core demo, prepare its release
records, verify the local runtime, and assemble tracked files and the exact
required build outputs in a fresh private directory.

```bash
set -euo pipefail
umask 077
revision=$(git rev-parse HEAD)
scratch=$(mktemp -d)
assembled="$scratch/$revision"
python3 -IB tools/apeiros.py prepare-host
python3 -IB "$host/scripts/stage-release.py" --output "$assembled"
```

Proceed only after `assembled` is reported for the expected revision. The
result is private and contains the local provider catalog. Do not publish it.
Its digest identifies the tree built on this machine. It cannot authenticate
an untrusted checkout or builder. A failed assembly can leave a partial
directory. Use a fresh destination after correcting the reported error.

Have an administrator install that exact tree under a root-owned parent
whose ancestors are also root-owned, free of symlinks and protected against
other writers. The example assumes a pre-existing private group `apeiros`
containing only the runtime user, and a pre-existing `/srv/apeiros/releases`.
Use a fresh destination. No installed file may be writable or hardlinked.

```bash
release="/srv/apeiros/releases/$revision"
sudo mkdir -m 0700 -- "$release"
sudo cp -R --no-preserve=ownership -- "$assembled/." "$release/"
sudo chown -R root:apeiros -- "$release"
sudo find "$release" -type f -perm /111 -exec chmod 0550 {} +
sudo find "$release" -type f ! -perm /111 -exec chmod 0440 {} +
sudo find "$release" -depth -type d -exec chmod 0550 {} +
```

## Initialize one workspace

Switch to the unprivileged runtime user. Select the exact installed
40-character Git commit in place of `FULL_COMMIT` below. Use a dedicated
state root outside the installation, Git repositories and other Stores.
Use short absolute paths without symlinks. The four mutable directories
must be distinct, private and owned by this user.

```bash
set -euo pipefail
umask 077
export RH_MISSION_HOST_RELEASE_COMMIT=FULL_COMMIT
export RH_MISSION_HOST_REPO_ROOT="/srv/apeiros/releases/$RH_MISSION_HOST_RELEASE_COMMIT"
export RH_MISSION_HOST_PROJECT_ID=project.birch_swinnerton_dyer
export RH_MISSION_HOST_MISSION_ID=mission.bsd.autonomous.1
# Or for the Collatz charter:
# export RH_MISSION_HOST_PROJECT_ID=project.collatz
# export RH_MISSION_HOST_MISSION_ID=mission.collatz.autonomous.1
export RH_MISSION_HOST_PYTHON_PATH=/usr/bin/python3
state="$HOME/experiment"
export RH_MISSION_HOST_RUNTIME_DIR="$state/run"
export RH_MISSION_HOST_GOALS_ROOT="$state/goals"
export RH_MISSION_HOST_WORKSPACE_ROOT="$state/store"
export CODEX_HOME="$state/codex"
cd "$RH_MISSION_HOST_REPO_ROOT"
host="$PWD/systems/workstation_control/services/rh-mission-host"
operate=(node "$host/dist/operate.js")
```

Reuse those environment settings whenever you operate this installation.
The following setup is for a new workspace only. It creates a local
scientific record, leaving the Mission quiescent. An interrupted opening
can be inspected using `init --resume --dry-run` and the original path.
Use `--resume` only for that interrupted opening.

```bash
mkdir -m 0700 -- "$state"
mkdir -m 0700 -- "$RH_MISSION_HOST_RUNTIME_DIR" "$RH_MISSION_HOST_GOALS_ROOT" "$CODEX_HOME"
init=("$RH_MISSION_HOST_PYTHON_PATH" -IB tools/apeiros.py init --project "$RH_MISSION_HOST_PROJECT_ID" --workspace "$RH_MISSION_HOST_WORKSPACE_ROOT")
"${init[@]}" --dry-run
"${init[@]}"
"${operate[@]}" --dry-run
```

The Host dry run reads local inputs and checks the release, profile,
executables, role carriers and environment. It does not open the Store,
take the Host lease, read credentials, test sandbox operation or contact a
provider. A missing private login file is expected before sign-in. Exercise
the same local sandbox probe that the Host will run under its startup lease.
Use the empty dedicated home, from the installed release root.

```bash
env -i HOME="$HOME" CODEX_HOME="$CODEX_HOME" PATH=/usr/bin:/bin \
  "$host/runtime/codex" -c 'sandbox_mode="read-only"' \
  -c 'shell_environment_policy.inherit="none"' \
  -c 'shell_environment_policy.set.PATH="/usr/bin:/bin"' \
  sandbox -- /usr/bin/true
```

Expect a zero exit status. If the sandbox refuses to start, resolve the
reported OS dependency before continuing. Keep the sandbox enabled.

Use the native CLI's `login --help` to select a supported interactive sign-in to
your own authorized account with file-backed storage in this dedicated
`CODEX_HOME`. Keep runtime state, credentials, diagnostics and transcripts
private. Use the default clean environment without personal overrides.

```bash
"$host/runtime/codex" login --help
# Sign in interactively using your approved method before proceeding.
"${operate[@]}" --dry-run
```

Check that `private_login_file_present` is true. This is a file ownership
and permissions check. It makes no claim about access or remaining quota.

## Start, observe and stop

The next command runs in the foreground and can immediately request paid
inference. Start exactly one Host per workspace, retaining its original
runtime directory, goals, credentials and installed release across restarts.

```bash
"${operate[@]}" start --allow-provider-requests
```

In a second shell under the same runtime user, repeat the environment
settings and use the local owner commands. A pause requests a durable hold.
Check that it completes and participants suspend. Keep the original pause
ID. After an interrupted request, inspect the operation ID printed before
dispatch and check the current holds before deciding whether to retry.

```bash
"${operate[@]}" status
"${operate[@]}" pause
"${operate[@]}" operation PAUSE_UUID
"${operate[@]}" status
```

To **resume paid work**, release only your own active hold with
`"${operate[@]}" resume PAUSE_UUID`. A quota hold requires restored
capacity on the same account. Do not delete state files or locks to force
a restart. Use Ctrl-C or SIGTERM for orderly closure and wait for the
process to finish. Closure alone does not create a durable pause. Starting
again with no active hold can resume work immediately.

## Optional components

The calculation tool can run a participant's own program, retain inputs,
report workspace space and recover qualified work. The preinstalled
calculation bundle and underlying disk availability remain unconfigured.
The [CPU source kit](../../../mathematical_research/packages/research_calculations/README.md)
and [Lean example](../../../mathematical_research/packages/research_lean/README.md)
are separate resources. The standalone launch mounts the read-only release
for researchers. It makes no private toolchain available.

[Discovery](../../../mathematical_research/services/research-discovery/README.md)
is optional. Leave `RH_RESEARCH_DISCOVERY_SOCKET` and
`RESEARCH_SHARED_LIBRARY_SOCKET` unset unless you have configured and
authorized separate private read services.
