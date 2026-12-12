# Checked calculations for Mathematical Research

These are optional, release-bound CPU operations for the existing
`rh_mission_calculation` tool. A researcher chooses the question, acceptable
evidence and stopping rule. The Host binds the program, materials and original
execution. The numerical code checks a finite computation. Only the research
owner can interpret the findings or decide what to do next.

## Choose a calculation

| Question | Entry point | What to check |
|---|---|---|
| What would make this calculation practical? | `calculate.py assess` | Pilot units, unmeasured phases, peak additional space, interruption cost and the decision the result could change. |
| Can an enclosure settle the sign of the first derivative? | [eight](eight/README.md) | Physical curve, conductor, odd functional equation, frontier, complete block audit, omitted terms and whether the interval excludes zero. |
| What is a signed sum of specified level-90 evaluations? | [level90](centers/README.md) | All required orbit rows, supplied transformations and terms, exact finite sum, arithmetic and Taylor error, and any outer errors still to supply. |
| Could this exact reduction run faster on the GPU in a staging experiment? | [Blackwell tiles](blackwell/README.md) | Byte equality with an independent reference and time through delivery, including conversion, transfers and checking. |

The reproducible controls use public curves or generated schedules. They are
useful for checking implementations. They do not select a research problem.
Do not turn an incomplete range into an exclusion, a sample into a complete
orbit, an inconclusive sign into zero or a bounded sum into a proof of a
derivative or rank.

## Discover and decide

1. Request `{"action":"usage"}` from `rh_mission_calculation`. Read
   `calculationTools`, `storage` and `custody`. An unconfigured installation
   offers no installed package. With an invalid installation stop relying on
   its files and have the operator check the selected deployment.
2. Use the listed absolute entrypoint. The examples below call it `$entry`.
   Run in the owning private workspace. The two format choices are compact
   JSON and indented JSON with the same meaning.

```sh
/usr/bin/python3 -I -B "$entry" usage --format text
/usr/bin/python3 -I -B "$entry" check
/usr/bin/python3 -I -B "$entry" assess < decision.json
/usr/bin/python3 -I -B "$entry" estimate < eight-parameters.json
```

3. Use the question, decision criterion and measured phases in
   `usage.assessment.example` as a shape. Replace every example value.
   For storage, pass the Host's actual usage observation. Missing or stale
   physical headroom stays unknown. A smaller guest or host observation can
   rule a run out. A positive fit never reserves space. `estimate` separately
   checks working **memory** for the supplied eight-curve parameters and
   actual input files. Include active competing work in the decision.
4. Keep important decisions, including declined or reduced ones, in the
   ordinary scientific Evidence record with the pilot identity and checks.
   `evidenceDraft` uses a searchable `calculation-<obstacle>` term. The command
   makes no scientific write. A pilot projection assumes the same rates
   for the named phases only.

Forecast `total`, `done` and `peakAdditionalBytes` accept unsigned decimal
strings. Use these for integers exceeding 9,007,199,254,740,991. For example,
`"peakAdditionalBytes":"65000000000000000000"` describes 65 decimal exabytes
exactly. Measured pilot counts and storage observations remain safe numeric
values. An overflowing phase or sequential duration is null with an explanation
in the draft. With no measurements the sequential duration is unknown.

## Launch, check and share

Use the program bytes from `check.program` unchanged, including quoting.
Capture those bytes with the existing inline source route. Supply its exact
reference, SHA-256 and actual stop and resume qualification. Set
`parameters.calculationPackage` to the verified package pin returned by
usage and check. The Host checks this pin again when admitting work. A
new product needs its own identity. Pinning does not qualify an untested
invocation, authenticate arbitrary files or give permission to use the GPU.

Choose parameters from `usage.managed`. Declare each input's exact identity
in order. Use paths relative to the private calculation directory. For
`level90` use one plan, optionally followed by matching paired evidence, or
one ordered batch of plans. Omit the plan and batch only for controlled
measurements. For `eight` use physical model rows, bad-prime data and the
optional stronger frontier. Use fresh absolute progress and state receipt
paths in the workspace. Select `workstation_control.rh_calculation_progress.v1`
as the progress identity.

Workspace programs remain independent of the installed package. For a new
program that wants the same progress display, use the Host's
`custody.read.progress` identity in the plan. Atomically replace its fresh
progress file with an object like this, copying the three invocation fields
from `RH_CALCULATION_STATE` and reporting actual counters.

```json
{"schemaVersion":"workstation_control.rh_calculation_progress.v1",
 "calculationId":"example","runToken":"example-run","sourceIdentity":"example-source",
 "unit":"blocks","completed":48,"total":240,"initialCompleted":40,"elapsedSeconds":16}
```

Here 40 blocks came from a saved basis and eight more took 16 seconds in
this invocation. Choose a countable unit that fits the numeric progress
fields. Never repurpose an existing registration, receipt or progress path.
The progress file is separate from the durable state receipt.

Use `action=launch` or, for a retained schema, `action=register` with
`plan.launch=true`. Preserve the stable calculation ID on a lost reply.
Use the original execution ID and calculation ID for `read`. The native
command and retained receipt determine the outcome. A sampled rate,
even at 100%, cannot certify a completed result. Confirm the package,
input scope, checked result and error bound before relying on a conclusion.

SIGINT and SIGTERM request a checkpoint. Use `continuation` for a saved
receipt with exit 75. For another execution use the Host's verified
delivery and keep its completed mapping separate from the original basis.
Use a new run token, fresh output paths, the same program, input identities,
package and parameters. Only declared checkpoint members are accepted.
The numerical owners describe repeated work and recovery. An error without
a verified receipt needs diagnosis before another attempt.

Share private inputs and inspected source using the existing
`rh_mission_message` file capture and delivery, together with the commands,
package identity, applicable scope, checks and fallback. A recipient checks
the installed pin independently. A calculation checkpoint crossing an
execution boundary still needs the calculation tool's delivery route.
For paired reuse, [choice.py](choice.py) compares the actual checked bytes
or the common statement independently established by each certificate.
Keep each certificate. A winning name in an old report cannot select code.

## Installation and staging experiments

[Private operational or separate-project material omitted.]