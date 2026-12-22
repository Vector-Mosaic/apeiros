# Research Core

A scientific workspace holds a Mission and its changing mathematical
record. A Git commit fixes the initial charter. A **project commit**
counts a committed scientific or organizational change in that workspace.
A candidate and an admitted claim have separate identities. A revision
and digest let another participant recover the precise argument under
discussion even if later work supersedes it.

Start with the [architecture](../../../../docs/architecture.md) and
[offline review](../../../../docs/reproducing.md). For a persistent
**inactive** project, use the preparation utility below.

## Prepare an inactive foundation

From a clean checkout, use the same unprivileged account and Linux
dependencies as the [Core demo](../../../../docs/reproducing.md#2-reproduce-the-review-and-handoff).
Pick a private workspace outside every Git checkout and existing Store.

```bash
set -euo pipefail
umask 077
python3 -IB tools/apeiros.py build
state=$(mktemp -d)
foundation=(python3 -IB tools/apeiros.py run -- python3 -IB scripts/tools/prepare_research_mission.py
            --workspace-root "$state/foundation" --source-commit "$(git rev-parse HEAD)")
"${foundation[@]}" prepare
"${foundation[@]}" inspect
```

Check for `prepared_inactive`, `operating_mode` equal to
`inactive_foundation`, project commit 0 and a null writer epoch. Pass
`--project-id project.collatz` to prepare the Collatz foundation instead of the
default BSD charter. Preparing
the same foundation again checks the existing binding. A different source
or another project cannot silently adopt it. The command leaves the
workspace in the directory named by `$state`. Choose persistent storage
for work you want to keep.

The foundation has no active participant or attached provider. The
`read` operation requires a configured Discovery source. For a standalone
search exercise, use [the demo with Discovery](../../../../docs/reproducing.md#3-add-retrieval-from-the-same-investigation).
The [Host installer](../../../workstation_control/services/rh-mission-host/README.md#initialize-one-workspace)
opens a different fresh workspace. Give it an absent path.

## Reading the implementation

| Question | Code |
| --- | --- |
| What is the target and how is it pinned? | [Target](research_core/scientific_target.py) · [Snapshot](research_core/canonical_snapshot.py) · [Opening](research_core/opening_science.py) |
| How does one participant's operation enter the system? | [Interface](research_core/mission_interface.py) · [Operation contract](research_core/mission_operation_contract.py) |
| What protects a writer and a transition? | [Operation lease](research_core/workspace_operation_lease.py) · [Store](research_core/workspace_store.py) · [Organization](research_core/mission_organization.py) |
| How do scientific records and derived indexes relate? | [Evidence](research_core/evidence_store.py) · [Native dispatch](research_core/native_store.py) · [Index implementation](native_index_engine/src/lib.rs) · [Discovery feed](research_core/discovery_feed.py) · [Collections](research_core/discovery_collections.py) |
| How do researchers compare revisions or trace contributions? | [Scientific comparison](research_core/scientific_comparison.py) · [Contribution retrieval](research_core/contribution_retrieval.py) · [Research decisions](research_core/research_decisions.py) |
| What can a reviewer actually do? | [Formal assignment](research_core/formal_assignment.py) · [Intermediate authority](research_core/intermediate_admission_authority.py) · [Complete claim](research_core/complete_claim_admission.py) |

Core implementations also contain readers and recovery helpers for earlier
workspace formats. No migration from a private site is part of this release.
Use the documented entry points. Direct edits to SQLite tables, embedded
evidence or revision files can invalidate the record.

## Run the native index tests

```sh
cargo test --locked --manifest-path systems/mathematical_research/packages/research_core/native_index_engine/Cargo.toml --lib
```

Four large calibration exercises are marked ignored by the crate.
[Python tests](../../../../docs/reproducing.md#more-checks) exercise the
scientific interfaces and invariants that surround native dispatch.
