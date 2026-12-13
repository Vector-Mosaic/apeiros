# Checked calculations for Mathematical Research

The Mission Host can offer these CPU operations through `rh_mission_calculation`.
Choose the question, acceptable evidence and stopping rule for your own work.
The Host records the program, materials and original execution. The numerical
code checks a finite computation. Its interpretation belongs to the researcher.

## When you need your own computation

Use the [engineering guide](engineering/README.md) to work out what
would settle the question. You can write your own program, request help,
compare methods, run a checked search in pieces and share what works.
Keep the exact inputs, mathematical scope, checks and limitations with the
result. The supplied operations cover specific questions.

## Choose a calculation

| Question | Use | Check before drawing a conclusion |
|---|---|---|
| Could I finish this calculation at the proposed scale? | [`assess`](#assess-feasibility) on any proposed workload | Pilot units, unmeasured phases, additional storage, interruption cost and the decision the answer could change. |
| What is the sign of `L'(E,1)` for a curve with odd functional equation? | [`eight`](eight/README.md) for one or more curves | Physical model, conductor, root number, cutoffs, complete block audit and whether the enclosure excludes zero. Degrees 3 and 8 are polynomial degrees. |
| What is a signed sum of specified level-90 evaluations? | [`level90`](centers/README.md) with a plan or ordered batch | Complete orbit, transformations, supplied terms, exact finite sum, arithmetic and Taylor error, and any remaining outer errors. |

Public curves and generated schedules let you check the implementation.
A sample cannot exclude cases outside its range. An enclosure containing
zero leaves the sign open. A finite sum alone cannot establish a complete
derivative or rank.

For a supplied level-90 plan or batch, the installed launcher's `usage`
lists `managed.jetMethods`. The default `literal` generates the 106
coefficients per row independently of the optional
[Cartesian method](centers/README.md#optional-cartesian-fourier-charts).
If `chart-fixed` is listed and the CPU supports it, try it on a full
representative center. Compare time through verification and the final
error bound. Keep the method fixed through recovery.

For one dense plan, look for
[`managed.level90Tensor`](centers/README.md#compact-character-products).
It keeps each pattern's polynomial and checks the signed sum and error.
Measure a representative call through verification, including disk use.
The installed entrypoint lists guides for the available methods under
`managed.guides`. If the geometry, weights or requested derivative differ
from the guide, use an appropriate program for that calculation. The pilot,
capture, interruption and sharing procedures below also apply to your own
programs.

For many independent centers, look for `managed.level90Parallel`. Use
`estimate` with the proposed batch and package pin in the directory of
the input. See [parallel centers](centers/README.md#parallel-centers)
for guest and physical space checks, how to measure a useful speedup
and how to recover. A single batch can use several centers' worth of RAM
and scratch. Account for other workers running at the same time.

## Discover and verify the installation

Request `{"action":"usage"}` from `rh_mission_calculation`. Read
`calculationTools`, `storage` and `custody`. The package is optional.
Existing workspace programs have their own qualification and custody.

| `calculationTools.state` | Next step |
|---|---|
| `installed` | Use the absolute `entrypoint` in a current `calculationTools.operations` row. Keep `calculationTools.calculationPackage`, the package ID and manifest identity. |
| `unconfigured` | This release offers no installed package. Use an independently supported program if appropriate, or request the capability. |
| `invalid` | Stop using the package and report the installation problem for the operator to resolve. Preserve any original work and receipts. |

For your own programs, look for `calculationTools.engineering` even when
no listed operation fits. Its `guide` explains how to build and compare methods.
A non-null `nativeSdk` identifies the companion C++ and Rust toolkit.
When present, `expressionCpu` points to the CPU recurrence guide.

In your private calculation directory, set `entry` to the absolute path
from current Host usage. For details, including on older releases, use
the entrypoint's `usage` for parameters, examples and `managed.guides`.
Look for `engineering`, `assistance` and `native` there. The `check` command
rehashes the installation and numerical dependencies.
The default format is compact JSON. `--format text` indents the same data.

```sh
/usr/bin/python3 -I -B "$entry" usage --format text
/usr/bin/python3 -I -B "$entry" check
```

Compare `check.calculationPackage` with the **whole** Host pin. For supplied
methods match the operation and `check.program` to the installed usage.
If checking fails or the pins differ, refresh Host usage and check the
newly listed entrypoint. Report any persistent mismatch.

After a release change, keep earlier results, checkpoints and trials with
their original pin and evidence. Read registered work by its original IDs.
`continuation` can return a saved basis and `trialResume` can format an old
receipt even when the corresponding package is no longer available.
Neither permits resumption under a different pin. Preserve useful blocked
checkpoints and tell the responsible researcher or executive. For new work
capture the current program, including any changed absolute paths, and
qualify it under the current pin. Stop and resume evidence must match both
the exact program and the pin. Reuse applicable demonstrations, including
those for independent programs unaffected by the release change.

## Assess feasibility

Use the entrypoint's `assessment.example` as the shape of `decision.json`.
Replace its question, decision criterion, obstacle, disposition, unresolved
result and reason to revisit. Include recovery costs when relevant. Supply
only phases with a representative pilot, using the same unit for the counts
and a positive elapsed time in seconds. The dispositions are `planned`,
`reduced`, `deferred`, `declined` and `completed`.

```sh
/usr/bin/python3 -I -B "$entry" assess < decision.json
```

For storage pass the Host's actual `storage` object and estimate
`peakAdditionalBytes`. Either the available guest space or shared backing
space can rule out a run. A missing or stale physical observation leaves that
part unknown. For `eight`, [estimate memory separately](eight/README.md#memory-storage-and-scale)
with the same private files and parameters. Estimates reserve no resources.

For large sign calculations, start with the automatic layout and schedule.
The estimate includes any declared fallback. Inspect the planned batches
before narrowing a useful computation for memory reasons. The calculator
can share prime work between verified quadratic twists and split unrelated
curves into memory-fitting batches. Keep the same physical input models
and original package pin through any recovery.
Account for concurrent work.

`total`, `done` and `peakAdditionalBytes` accept canonical unsigned decimal
strings. Use these above 9,007,199,254,740,991. For example,
`"peakAdditionalBytes":"65000000000000000000"` describes 65 decimal exabytes
exactly. Pilot counts and storage observations remain safe numeric values.
The projection assumes sequential measured phases at their pilot rates.
An overflowing phase or sequential duration is null with an explanation in
the draft. With no measurements the sequential duration is unknown.

`assess` writes no scientific record. Keep consequential decisions, including
reduced or declined runs, with their pilot identities and checks in ordinary
scientific Evidence. `evidenceDraft` includes a searchable
`calculation-<obstacle>` term.

## Retain the program and inputs

For your own program, retain your exact source, dependencies and inputs.
The [range example](engineering/range.md) shows how to use the installed
library with a different inline program and its own source identity.

For supplied methods retain the **decoded string** `check.program` as UTF-8,
including its exact quoting and spaces. Do not append a newline. The JSON
wrapper and its output line ending are outside the program. Its identity
is `sha256:` followed by the lowercase hexadecimal SHA-256 of those UTF-8
bytes. In a fresh private workspace this writes the source once and prints
the pin to verify against Host usage.

```sh
/usr/bin/python3 -I -B - "$entry" <<'PY'
import json, subprocess, sys
check = json.loads(subprocess.check_output([sys.executable, "-I", "-B", sys.argv[1], "check"]))
with open("program.sh", "xb") as output:
    output.write(check["program"].encode("utf-8"))
print(json.dumps(check["calculationPackage"]))
PY
```

Use `rh_mission_message` with `operation=pack_files` to capture this file
and the actual input files. The following example assumes the workspace root
as the calculation directory and uses the [public curve example](eight/README.md#input-files).

```json
{"operation":"pack_files","paths":["program.sh","models.txt","bad.txt"]}
```

Check for `status=packed` and match each returned `files[]` row by `path`.
For each row set `reference` to its `artifact_handle` and `identity` to
`"sha256:" + row.sha256`. The top-level `capture_handle` addresses the whole
Capture for sharing. Each plan material needs its individual file handle.

| Plan field | Value in this example |
|---|---|
| `source` | The reference and identity from `program.sh`. |
| `qualification.sourceIdentity` | The same `source.identity`. |
| `inputs` | The reference and identity objects for `models.txt` then `bad.txt`. |
| `resume.needed` | Include the same retained input objects and the reference and identity of any other retained material needed for continuation. |
| `parameters` | Start with the entrypoint's `managed.eight`. Use `curves="models.txt"` and `bad="bad.txt"` and add `calculationPackage` with the verified pin. |

The `pack_files` paths are relative to your private workspace. The paths in
`parameters` are relative to the calculation working directory. Keep real
files there with the captured bytes. A retained handle alone supplies no
local file. For `eight` declare the optional fallback file last. For
`level90` declare the plan followed by any comparison report, or declare just
the batch file. Generated controls take no plan. If reusing a report for a
control, declare that report.

## Format a first stop and resume trial

Reuse applicable demonstrations when the same source and package are
supported and the recovery behavior applies. For a first demonstration,
the assigned owner can ask `rh_mission_calculation` to format the commands
without a local Host installation. **The Host retains the request and reply
for both inspections.** Keep credentials out. The formatter reads no worker
files, registers and launches nothing, and establishes no qualification
or new authority. `trialCommand` checks the supplied package pin against
the installed release. If that fails, [refresh usage and check the installation](#discover-and-verify-the-installation).

Let `usage` and `check` be the entrypoint's decoded replies and `packed`
the `pack_files` reply. The Python example builds tool arguments in the
private calculation directory. Choose authorized inputs with enough work
to observe a stop. The small public curve can finish too quickly. Use a new
token of at least 16 non-space characters and fresh paths. Include exactly
the nine metadata fields, with both initial `None` values set to `null`
in JSON. Keep the program and metadata together within 64 KiB.

```python
import hashlib
from pathlib import Path
from uuid import uuid4

def material(path):
    row, = [f for f in packed["files"] if f["path"] == path]
    return {"reference": row["artifact_handle"], "identity": "sha256:" + row["sha256"]}

source = material("program.sh")
program_digest = hashlib.sha256(check["program"].encode("utf-8")).hexdigest()
if source["identity"] != "sha256:" + program_digest:
    raise ValueError("Captured program differs from check.program")
inputs = [material("models.txt"), material("bad.txt")]
parameters = dict(usage["managed"]["eight"], calculationPackage=check["calculationPackage"])
metadata = {
    "calculationId": "curve-trial", "runToken": uuid4().hex,
    "sourceIdentity": source["identity"], "parameters": parameters, "inputs": inputs,
    "progress": {"identity": "workstation_control.rh_calculation_progress.v1",
                 "reference": str(Path.cwd() / "trial.progress")},
    "stateReceiptPath": str(Path.cwd() / "trial.receipt"),
    "resumeFrom": None, "resumeMaterials": None,
}
request = {"action": "usage", "plan": {"trialCommand": {
    "program": check["program"], "metadata": metadata}}}
```

Submit `request` to the tool. Inspect the program. The original owner runs
the exact returned `source_command` string in the assigned native workspace.
For the managed interruption, an authorized director in a separate execution
holds the target assignment with `set_work_state`, waits for admitted tools
to settle, interrupts and polls with the same `source_command`, then verifies
the saved receipt, exit 75 and settled descendants before resuming the
assignment. A raw terminal interrupt supplies no managed control receipt.

A trial runs before registration. A Mission pause can stop the director
and send SIGTERM to the trial while the director is unable to interrupt
it. Check that even a reused wrapper handles that stop. Settle children,
finish any safe checkpoint and exit promptly without waiting for another
signal or a message. Use 75 only for a valid saved receipt.
Keep this saved work separate from proof of the directed
interruption. If that proof is missing, arrange the controlled trial again
when the director can act.

Format the second request with the **owning execution ID** and actual saved
receipt object of up to 1 MiB. Pass the entire decoded object to the tool.
Do not hash raw JSON or substitute a filename. Formatting a supplied object
cannot authenticate the underlying checkpoint.

```python
request = {"action": "usage", "plan": {"trialResume": {
    "executionId": owning_execution_id, "receipt": saved_receipt}}}
```

Copy the returned `resumeFrom` object into the trial metadata. Use a new
token and fresh progress and receipt paths. Keep `resumeMaterials` null
for the same workspace. Format another `trialCommand` with the unchanged
program, inputs and parameters. The owner runs the resumed trial from
that basis. Retain the managed stop and source-matched terminal polls for
both runs, including the actual `custody_reference` objects for
`qualification.evidence`. Confirm the resumed calculation completed and
its descendants settled. Describe why the demonstration covers this work
and how much computation may repeat.

## Launch, check and share

Follow the Host's current `custody` contract for the full plan, including
actual evidence of stopping, saving and resuming the retained inline source
with the same package. The Host checks the pin again when admitting work.
Pinning establishes identities only. The Host can derive the command from
the captured program and supplies
`RH_CALCULATION_STATE` to it. For the same two input files as above, use
`source` as the plan source and `inputs` for both `plan.inputs` and
`plan.resume.needed`. If the inputs change, capture and bind the actual
files. Use fresh, distinct absolute paths for
`progress.reference` and `stateReceiptPath` in the calculation directory.
Set `progress.identity` to `workstation_control.rh_calculation_progress.v1`.

Use `action=launch` or, for a retained schema, `action=register` with
`plan.launch=true`. Reconcile a lost reply using the original calculation ID
and unchanged request. Use `read` with the original `execution_id` and
`calculation_id`. Check the native outcome, verified receipt, named files,
mathematical scope and error bounds. Even a 100% progress sample can precede
a failed check. Exit 0 needs a completed receipt.

A stop via SIGINT or SIGTERM can produce a saved receipt with exit 75.
Read `continuation` for the verified saved basis. Preserve the program,
input identities, package and parameters. A successor needs its own
`plan.calculationId`, run token and fresh paths. Keep the predecessor's
ID inside the unchanged `resumeFrom` object. If the workspace changed,
use the calculation tool's verified delivery and keep the completed
mapping separate from the original basis.
The numerical launcher accepts only declared checkpoint members. The
operation guides explain what may repeat. An error without a verified
receipt needs diagnosis before another attempt.

For authorized sharing, give the recipient the `capture_handle`, applicable
scope, commands, pin, checks and fallback. `rh_mission_message` with
`operation=unpack_files` verifies the files at a private destination.
Inspect received material and independently check the installed pin.
Checkpoint delivery across executions still uses `rh_mission_calculation`.
For [CPU comparison reuse](centers/README.md#compare-and-reuse-cpu-methods),
retain the checked evidence and each certificate. The [selector](choice.py)
compares exact bytes or the common statement established independently by
each certificate. It rechecks the result on each use.

## Progress for a workspace program

The installed launcher reports progress itself. An independently authored
program can use the same display by choosing the Host's
`custody.read.progress` identity and atomically replacing its fresh progress
file with an object like this. Copy the three invocation fields from
`RH_CALCULATION_STATE` and supply the actual counts.

```json
{"schemaVersion":"workstation_control.rh_calculation_progress.v1",
 "calculationId":"example","runToken":"example-run","sourceIdentity":"example-source",
 "unit":"blocks","completed":48,"total":240,"initialCompleted":40,"elapsedSeconds":16}
```

Here 40 blocks came from a saved basis and eight more took 16 seconds in
this invocation. Choose a countable unit that fits the numeric progress
fields. Never repurpose an existing registration, receipt or progress path.
The progress file is separate from the durable state receipt.
