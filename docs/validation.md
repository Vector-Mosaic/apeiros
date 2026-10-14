# Validation scope

The standalone extraction is checked on Linux with Python 3.12, Node.js 22 and
pnpm 10.14.0. Builds and checks run under a separate unprivileged account with
independent source and state. They do not use the author's private research data.

The software checks cover the Codex transport boundary, observation handling,
Mission Host, formal Attempt adapter, fresh canonical state, scientific operation
contracts, admission and the public command-line interface. Existing deterministic
tests use authored fixtures and test doubles. Cross-language integration tests
also execute the actual Python owner from the TypeScript Host.

During extraction, those checks found and corrected filesystem-dependent test
fixtures, stale fixture expectations and an invalid ordering in the fresh seed.
Provider-cache compatibility is checked separately against the operator's real
Codex installation. A test double does not establish provider access or native
sandbox behavior.

## Reproduce software checks

After the development environment in [setup](setup.md) is installed:

```bash
pnpm run build
pnpm run test:remote-core
pnpm run test:thread-core
pnpm run test:host
node --test services/rh-mission-host/scripts/import-model-catalog.test.mjs
python -m unittest discover \
  -s packages/research-attempt-adapter/research_attempt_adapter/tests
PYTHONPATH=packages/research-core/tests python -m unittest \
  test_validator test_validator_schema_parity test_mission_operation_contract \
  test_mission_owner test_canonical_admission test_rh_mission_cli \
  test_mission_attempt_runtime
```

The final command selects the core paths relevant to the standalone release.
Additional tests include growth and storage diagnostics; they are not a required
whole-system acceptance loop for a documentation change.

## October 14, 2026 refresh

The stable runtime refresh was qualified through source commit
`cd455c0e4ca26d82fbf029485b8032575a8e4980`.
It includes shared worker research reads, complete Strategy-history retrieval,
independent reads with ordered writes, completed-output custody, lossless SQLite
content storage and checkpoint repairs. It retains the SQLite implementation;
the experimental native storage engine is not included.

Checks ran on Linux with Python 3.12.3, Node.js 22.23.2 and pnpm 10.14.0, using
exact Git archives, an unprivileged account, separate directories and fresh state.
Each job was limited to one CPU core and 3 GiB RAM. Compilation and checks had
external networking disabled. Existing research installations were not changed.

The following passed:

- The complete TypeScript build and the transport, thread and Mission Host
  software suites, including real Python-owner formal reconciliation and
  checkpoint continuation.
- 120 selected Core checks covering the operation contract, shared research
  reads, retained history, content lifetime, timing, command-line behavior,
  backup/restore and native-runtime release identity.
- Release preparation from the exact archive, native-runtime verification,
  fresh initialization and inspection. These installation checks used the
  explicitly synthetic model catalog and did not authenticate an account.
- All four examples' mathematical checkers and authored real-store walkthroughs.
- The actual native child/helper tool-inheritance check, using the verified
  patched Codex executable and a local scripted provider.
- The actual native code-mode/Host/Python history check: exact inline and paged
  historical arguments, cancellation of a yielded read when its turn ends,
  completion of a retained write, and operator stop after checkpoint.

The checks exposed and corrected obsolete test expectations, a private
deployment-manifest assumption in archive tests, and incomplete synthetic native
model metadata. Affected checks were rerun; unaffected passing results were reused.
The final documentation update does not change executable source.

The native checks use a credential-free loopback provider supplying scripted
responses. They exercise real software and durable state, not model judgment or
new autonomous mathematical work. There was no new authenticated model run in
this refresh. The previously qualified native executable was verified and reused;
the portable source-build wrapper was not exercised by another full Rust build.
See [the runtime guide](native-runtime.md) for that dependency and its limits.

To run the additional history check after building and installing the native
runtime:

```bash
RH_HISTORY_NATIVE_CODEX="$PWD/services/rh-mission-host/runtime/codex" \
  node --test \
  --test-name-pattern='native code mode receives exact historical arguments' \
  services/rh-mission-host/dist/mission-host.test.js
```

Use an isolated environment without provider credentials. For Core tests running
from an extracted Git archive rather than a checkout, set
`MATHEMATICAL_RESEARCH_TEST_SOURCE_BUNDLE` to its exact uncompressed Git archive.
The test helper verifies source bytes through the same owner as installation.

## September live qualification

On September 23, 2026, runtime commit
`68b63f10b97f372f829f25f2c1311fc1630e3538`
completed a real Linux lifecycle check with Codex 0.153.4, `gpt-6-astra` / `ultra`,
Python 3.12.3, Node.js 22.23.2 and pnpm 10.14.0. The account, Codex home, research
workspace and release were separate from existing research installations. The
processes were limited to two CPU cores and 4 GiB RAM, with no GPU access.

- Prepared an immutable release from the exact source archive and imported model
  metadata from the authenticated operator's own Codex installation.
- Initialized the fresh public research workspace and inspected it successfully.
- Started the actual Mission Host and observed successful `rh_mission` tool
  responses from the real research owner.
- Requested an operator stop; the Goal paused, the Host exited successfully and
  the runtime lock was released.
- Restarted the same installation. The native thread resume succeeded, research
  interaction continued, and the retained workspace advanced from revision 5
  before restart to revision 18 after the second stop. Canonical authority stayed
  unchanged.
- Stopped the Host again: exit code 0, suspended Goal, released lock and no
  remaining test workload. Both runs closed their observation streams with zero
  dropped observations.

The focused software checks above passed across the extraction and relevant
targeted repairs. Unaffected results were reused; this was not a fresh run of
every repository test at the final documentation commit. Additional core growth
and storage diagnostics were not part of release acceptance.

This establishes initialization, real tool interaction and lifecycle recovery in
the tested configuration. It does not establish an RH result, mathematical
correctness of generated work, autonomous research productivity or every possible
provider failure path. The subsequent
[finite-free worked example](../examples/finite-free-localization/validation.md)
adds exact mathematical checks, a real-store walkthrough, and an observed fresh
executive retrieving and extending a retained correction. Its evidence and the
shell-launch defect it exposed are documented separately. The compact
[C90 companion](../examples/loewner-obstruction/validation.md) adds a rigorous
Loewner obstruction and a second authored real-store walkthrough; it does not
claim another live model run. Comparative evaluation remains future work.
Credentials, provider instructions and raw runtime traces are not published.

The [Jacobi construction](../examples/jacobi-extension/validation.md) adds exact
symbolic identities, a rational positive-root certificate and an authored
real-store walkthrough that preserves conditional dependencies. Its validation
does not certify the analytic target estimates or a larger Jensen theorem.

The [bounded Jensen case study](../examples/jensen-program/validation.md) adds
a finite retained-mass and phase-mixing argument, an interval/algebra checker,
and a real-store walkthrough preserving its conditional analytic dependencies.
Its evidence does not certify actual-source applicability or the larger Jensen
program. The four examples remain selected cases, not a comparative evaluation
or a measured autonomous-research success rate.
