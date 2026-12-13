# Parallel finite calculations in your own program

Use [range.py](range.py) when you can split a question into independent
half-open integer intervals. An index can name a parameter, a starting
state, a block of coefficients or an entry in a supplied list. You choose
the correspondence, the calculation on each interval and the final check.
The library uses the existing Goal, Host progress and calculation receipts.

## Try an exact enumeration

For a negative discriminant `D`, find primitive reduced positive definite
forms `[a,b,c]` with `b² − 4ac = D`. Use `|b| ≤ a ≤ c` and require `b ≥ 0`
when `|b| = a` or `a = c`. Then `−D ≥ 3a²`. It suffices to enumerate
`1 ≤ a ≤ floor(sqrt(−D/3))`. For each `a`, [the example](range_example.py)
tries each eligible `b` of the correct parity, checks divisibility to obtain
`c` and filters out common factors. For `D = −23` the answer is
`[1,1,6]`, `[2,−1,3]`, `[2,1,3]`.

Get `entry` from the Host's current
[installation](../README.md#discover-and-verify-the-installation).
In your private calculation directory this writes a fresh inline program
and prints its identity and parameters. Compare the full package pin with
Host usage. This is a workspace program with its own source identity.

```sh
/usr/bin/python3 -I -B - "$entry" <<'PY'
from hashlib import sha256
from math import isqrt
from pathlib import Path
import json, subprocess, sys

entry = Path(sys.argv[1])
check = json.loads(subprocess.check_output([sys.executable, "-I", "-B", str(entry), "check"]))
program = f"""exec /usr/bin/python3 -I -B - <<'COMPUTE'
import sys
sys.path.insert(0, {str(entry.parent)!r})
from engineering.range import run
from engineering.range_example import forms
raise SystemExit(run(forms))
COMPUTE"""
with open("forms.sh", "xb") as target:
    target.write(program.encode())
d = -10000003
parameters = dict(operation="range", calculationPackage=check["calculationPackage"],
                  range=dict(start=1, stop=isqrt(-d // 3) + 1, span=79),
                  options=dict(discriminant=d), inputPaths=[])
print(json.dumps(dict(sourceIdentity="sha256:" + sha256(program.encode()).hexdigest(),
                      parameters=parameters)))
PY
```

[Capture](../README.md#retain-the-program-and-inputs) `forms.sh` exactly.
Use its decoded text as `program` in the
[stop and resume trial](../README.md#format-a-first-stop-and-resume-trial),
its own captured material as `source`, the printed `parameters` and empty
`inputs`. This example can finish too quickly for a stop trial. Measure
your own representative case and use a sufficient bounded workload for the
demonstration. Keep applicable qualification evidence for that source and
pin through [launch and continuation](../README.md#launch-check-and-share).

## Inspect a completed result

Compare the original Host-verified receipt with your intended source,
parameters, ordered input identities and pin. Give the local copy of that
receipt as `receipt`. For shared results use the local file from verified
unpacking in place of the sender's path. Only use the trusted installed
library to read a received stream.

```sh
/usr/bin/python3 -I -B - "$entry" "$receipt" <<'PY'
from pathlib import Path
import json, sys
sys.path.insert(0, str(Path(sys.argv[1]).parent))
from engineering.range import verify

receipt = json.loads(Path(sys.argv[2]).read_bytes())
rows = verify(receipt["files"][0]["path"], receipt)
print("Intervals", len(rows), "forms", sum(len(values) for lo, hi, values in rows))
PY
```

`verify` reads the actual bytes and checks the binding, size, SHA-256,
interval alignment, uniqueness, final short interval and total coverage.
It returns `(lo, hi, value)` triples sorted by `lo`. The stream itself is in
completion order, which may vary. Reduce the ordered triples according
to your mathematical problem. A full stream establishes one result record
per requested interval. A callback can still omit cases or do incorrect
arithmetic. For the example, independently iterate over `|b|`, factor
`(b² − D)/4` into pairs `a ≤ c` and compare the full signed representatives.

## Adapt the program

Replace the import of `forms` with your function and call `run(compute)`.
This example counts hits of a polynomial congruence with the modulus
read from the first captured input.

```python
def compute(lo, hi, options, inputs):
    modulus = int(inputs[0].read_bytes())
    if modulus <= 0:
        raise ValueError("expected a positive modulus")
    k = options["k"]
    return sum((x**3 + k*x + 1) % modulus == 0 for x in range(lo, hi))
```

Use `options={"k": 5}` and `inputPaths=["modulus.txt"]`. Capture that file
and list its individual material in both `inputs` and `resume.needed`.
Use the actual retained program and inputs for the new question.

* Set `range.start` inclusive, `range.stop` exclusive and `range.span`
  positive. Bounds may be negative. Use canonical decimal strings beyond
  the JSON safe integer range. The number of shards must fit a positive
  safe integer. The last interval can be shorter.
* `options` is your JSON object and defaults to `{}`. `inputPaths` defaults
  to `[]`. Use a private relative path per declared input in the same order.
  The callback receives a tuple of private, byte-checked snapshot paths.
  Read them as data. Retain all code and other actual dependencies.
* Return one compact JSON value per shard. Use string keys and finite
  numbers. Decimal strings preserve large exact integers across clients.
  Keep the callback deterministic and free of external effects. Do not
  rely on execution order, the original filename or mutable process state.
* Start from a single-threaded Python program. The Linux coordinator forks
  persistent processes and dispatches a new interval as each one finishes.
  It uses the available CPU affinity up to the number of remaining shards.
  Set optional `workers` only for an actual constraint such as measured
  per-worker memory or internal parallelism. Keep parameters fixed on resume.

## Measure and recover

Choose a span large enough to amortize transfers and small enough that
even the slowest shard finishes within your stopping budget. Measure slow
parts of the domain, input copying, process startup, checking and reduction.
Check both guest and physical space. Account for input snapshots, the
original and resumed streams, the progress log and any delivered copies.
The coordinator tracks shard indices in memory during checking. `verify`
also materializes the returned values. Use compact summaries if possible.

Host progress reports `range_shards` with `initialCompleted` from the
verified predecessor. `range_restore` and `range_check` count records read
for recovery and final inspection. The private `rh-range-*` output directory
contains timestamped samples in `progress.jsonl` alongside `ranges.jsonl`.
Only the latter is needed as the saved result file. Check the terminal
receipt even if progress reached the total.

SIGINT or SIGTERM requests a drain. At most one assigned shard per worker
still needs to finish. Allow time to check and hash the stream before exit.
Exit 75 with a verified saved receipt supports continuation from every
recorded shard, including out-of-order completions. Use the exact Host
saved basis, fresh token and paths, matching source, pin, parameters and
ordered input bytes. Supply the separate verified delivery mapping after a
workspace move. The successor reads the predecessor once into its own new
stream, checks it and dispatches only missing intervals. It repeats the
stream check at the end. Exit 0 needs a verified completed receipt.

A failed callback, uncatchable termination or interrupted publication can
leave an unverified file. Preserve useful material and diagnose the outcome.
Only a Host-verified saved basis supports managed resumption. Do not launch
a large run until the actual stop, recovery, progress and cost bounds work
for its scale.
