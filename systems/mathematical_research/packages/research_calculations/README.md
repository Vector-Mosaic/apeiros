# Calculation kit

A useful result needs a clear question, coverage, an independent check and a
recovery plan. Try a two-shard calculation with Python's standard library,
then a generated C++ program or one of the numerical examples below.

These commands run on your computer. They require no account, server or model
calls. The package uses the same interval and receipt logic as the researchers'
tools, with a local source identity. A local receipt carries no Mission
authority, launch permission or proof status. The optional installed tool in
the Host can remain unconfigured.

## Try it in a private directory

From this package on Linux with Python 3.11 or newer, run the commands
below in one shell. Keep your working directory if you need the outputs.

```sh
set -eu
kit="$PWD"
work="$(mktemp -d)"
cd "$work"
python3 -IB "$kit/calculate.py" forms --receipt first.json
python3 -IB "$kit/calculate.py" verify --receipt first.json
```

The question asks for reduced primitive positive definite binary quadratic
forms `[a,b,c]` of discriminant −23. The second command reopens the receipt
and hash-checked interval records, checks the coverage and verifies each
returned form. Expect two shards and these three answers.

```text
[1,1,6]    [2,-1,3]    [2,1,3]
```

Here `b²−4ac = −23`, `|b| ≤ a ≤ c` and `gcd(a,b,c) = 1`. The sign convention
requires `b ≥ 0` on the two boundary faces. The inequalities imply
`3a² ≤ 23`, so considering `a = 1,2` is sufficient. For each `a` the
[callback](engineering/range_example.py) checks every eligible `b` and the
integrality of `c`. Checking coverage alone would miss a bug *inside* a
shard. The [range tests](engineering/range_test.py) independently enumerate
by factoring `ac` for each `|b|`, including a larger example and edge cases.

Try `forms --discriminant -10000003 --span 79 --receipt second.json`.
To interrupt, send SIGINT or SIGTERM. A saved checkpoint has exit code 75.
To continue in the same directory, repeat the command with the same
discriminant and span, add `--resume second.json` and name a **fresh**
receipt using `--receipt third.json`. Resume checks the binding to code,
inputs, parameters and saved stream before accepting earlier work.
Preserve the entire working directory at the original path. A hard kill
can preclude a saved receipt. A process can finish before a signal arrives.

The [range implementation](engineering/range.py) forks worker processes and
writes each completed interval once. Only the coordinator publishes a
receipt. Choose the shard span so one outstanding callback per active
process has a tolerable stopping cost. For another computation use a
trusted callback, provide your own source and dependency identities, and
check the returned mathematics independently. The [launcher](calculate.py)
shows how to construct a request for the supplied example. Work in a
directory you control. The local checks assume trusted code and receipts.

## Estimate costs before scaling up

```sh
python3 -IB "$kit/calculate.py" usage > usage.json
python3 -IB -c 'import json
print(json.dumps(json.load(open("usage.json"))["assessmentExample"]))' > pilot.json
python3 -IB "$kit/calculate.py" assess < pilot.json
```

Replace the example with your question, decision rule, obstacles and
measured pilot. At 10,000 units per 2 seconds, the sample projects 200
seconds for 1,000,000 units. The estimator assumes sequential measured
phases at pilot rates. Unknown phases remain outside the estimate.
Storage is observation only. If supplying a physical observation, bind it
to the same volume via `storage.selectedVolume` and `storage.physical.volume`.
An absent, mismatched or stale observation leaves that limit unknown.
Read [assess.py](assess.py) for the complete fields.

## Choose the computation

| Question | Work through | Additional dependencies |
|---|---|---|
| Can a fixed recurrence run across many inputs? | [Generate C++ and compare every word](engineering/README.md#compile-a-recurrence) | GCC with C++20 and OpenMP |
| Does a filter preserve the exact witnesses? | [Check a bounded search and complete character sums](engineering/README.md#test-exact-arithmetic) | GCC, OpenMP, GMP C++ headers and libraries |
| Can a finite enclosure settle a sign? | [Real and complex ball arithmetic](engineering/enclosure.md) | python-flint 0.8.0 |
| Can a first derivative exclude zero? | [Run and audit a public curve](eight/README.md) | GCC, GNU Make, GMP, FLINT 3, MPFR, PARI/GP and python-flint |
| Is this finite weighted sum correct? | [Check supplied level-90 terms](centers/README.md) | GCC, OpenMP and GMP, plus python-flint for analytic inputs |

The latter two methods have narrow mathematical contracts. Their
implementation checks address the supplied finite work. Interpretations,
missing terms, analytic hypotheses and any rank conclusion require separate
justification. Neither a GPU service nor external model access is required.

## Check the kit

From the original package directory, run the first command with the standard
library. The second needs python-flint. The other guides include their own
native checks. The source was exercised on x86-64 Linux with Python 3.12 and
GCC 13. Some native paths require the processor features named in the guides.

```sh
cd "$kit"
python3 -B -m unittest -v test_assess test_local engineering.range_test engineering.expression_test
python3 -B -m unittest -v engineering.enclosure_test
```

When adapting a method, keep its implementation, input bytes, compiler and
library versions, checks and measured costs together. Include preparation,
storage, transfer, validation and recovery before comparing methods.
