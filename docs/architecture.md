# The life of an argument

Apeiros is built around a question that survives its author. If a reviewer
objects to revision 3, a later researcher should be able to recover **revision
3**, see the objection and tell whether a change of hypothesis addresses it.
Resuming a chat alone cannot answer that question.

The [short demonstration](reproducing.md) exercises one path through the
architecture. The [research edition](https://vmosaic.com/research/bsd)
shows what accumulated in a much larger experiment. Scientific commit
numbers in either record belong to that workspace. Git commits identify the
software and its tracked project charter.

```mermaid
flowchart TD
    Charter["Project charter and role instructions"] --> Host
    Operator["Local operator"] --> Host["Mission Host · TypeScript"]
    Host <-->|"sessions and tools"| Workers["Participants and helpers"]
    Workers <-->|"local work"| Calc["Programs, receipts and checks"]
    Host <-->|"requests with participant identity"| Bridge["Python bridge"]
    Bridge --> Core["Research Core · authority and transitions"]
    Core --> Store["Store · SQLite writer and evidence files"]
    Store <-->|"inside a write"| Native["Native index · Rust and C"]
    Store -->|"authorized revisions"| Discovery["Optional Discovery index"]
    Discovery -->|"hits and source references"| Core
```

## 1. Give work a durable owner

The [charter](../systems/mathematical_research/projects/birch_swinnerton_dyer/README.md)
fixes the scientific question. A Mission is a continuing attempt to answer
it. An executive with project-wide responsibility, called
[Role1](systems/mathematical_research/Instructions/executive/role1/AGENTS.md),
can open investigations and assign responsibility. A
[researcher](systems/mathematical_research/Instructions/Researcher.md)
can work on a specific argument. A [helper](systems/mathematical_research/Instructions/Helper.md)
works within its parent's responsibility.

An assignment, a participant, a running execution and a model thread are
distinct identities. In the [demonstration](../tools/demonstrate.py), look
at `Scenario.launch`. A launch becomes an authorized dispatch. Core then
binds an execution and thread to it. A later operation carries the actual
participant binding. The [organization rules](../systems/mathematical_research/packages/research_core/research_core/mission_organization.py)
derive permitted changes from the current record at commit time. A past
response cannot authorize unrelated future changes.

Read the [research method](systems/mathematical_research/Research_Method.md)
for how to choose and pursue a question. The [organization design](systems/mathematical_research/Mission_Organization.md)
describes the division of responsibility. The [operator guide](operators.md)
identifies the parts enabled in this release.

## 2. Separate model execution from scientific authority

The [Host](../systems/workstation_control/services/rh-mission-host/README.md)
runs participant sessions. It gives a participant role-specific instructions,
exposes tools, records delivery and observes stops. The
[native runtime](../systems/workstation_control/ops/native_codex/README.md)
extends a pinned upstream Codex version for managed participants, helper
events, authorization of inference starts and recovery.

The [bridge](../scripts/tools/rh_mission.py) passes an operation and its
binding into [Core](../systems/mathematical_research/packages/research_core/README.md).
The Store checks the request against the current state, journals it and
performs a serialized scientific write. Many calculations or conversations
can proceed independently. Their writes must agree on what changed and
which earlier revisions justified it.

The [native index](../systems/mathematical_research/packages/research_core/native_index_engine/src/lib.rs)
maintains derived data used inside Store operations. Its local shared
library is selected by path and digest. The [search service](../systems/mathematical_research/services/research-discovery/README.md)
is a second, independently built index. It supports finding and rereading
passages. Search results have no scientific write authority.

## 3. Make an objection specific enough to survive a handoff

A candidate combines an exact statement, mechanism, scope and limitations.
An admission case names a particular revision by identifier and digest.
The [reviewer](systems/mathematical_research/Instructions/Restricted_Review.md)
receives a grant for that assignment. The first review in the demonstration
tests the author's attempt to use someone else's grant and verifies the
specific permission failure.

For the stronger cube question the first reviewer records a material
objection. Nothing enters the intermediate claim index. The second candidate
cites a reproducible arithmetic check. A new reviewer considers that exact
submission. The [commit-time authority](../systems/mathematical_research/packages/research_core/research_core/intermediate_admission_authority.py)
allows a bounded claim to become available to later participants. The
demo verifies that there was no complete-result or public effect.

A separate [complete-claim process](../systems/mathematical_research/packages/research_core/research_core/complete_claim_admission.py)
applies to a purported solution of the project itself. Passing an internal
review conveys neither mathematical certainty nor permission to publish.
The [research protocol](systems/mathematical_research/Operations/Research_Protocol.md)
and [vocabulary](systems/mathematical_research/Vocabulary.md) explain how to
read those distinctions in the record.

## 4. Recover the work and check its scope

The demo releases its writer and reopens the workspace. A new participant
requests `canonical:claims/claim.demo-cube-collisions@1`. Core returns the
same claim reference and digest. With Discovery enabled, the reader also
locates the equation in the index and rereads the passage, while the
scientific commit stays unchanged.

Here are three different recovery problems worth following into the code.

| Interruption | What survives | Where to inspect |
| --- | --- | --- |
| A model session stops | The Host reconciles the participant and its obligations with the recorded execution | [Participant recovery](../systems/workstation_control/services/rh-mission-host/src/participant-helper-recovery.ts) · [Host lifecycle tests](../systems/workstation_control/services/rh-mission-host/README.md#exercise-the-full-lifecycle-offline) |
| A numerical job stops | The program can verify completed ranges against its inputs and resume unfinished work | [Checkpoints and an exhaustive example](../systems/mathematical_research/packages/research_calculations/README.md) |
| A proposed result fails | The earlier statement and objection remain available for a successor to evaluate | [Worked research episodes](../examples/README.md) · [Correction and composition](systems/mathematical_research/Research_Method/Composition_And_Correction.md) |

`rh` in older filenames and commands comes from the Riemann Hypothesis
project. The current Host launch guide uses the BSD charter. Switching to a
new problem requires implementing and checking the project's scientific
target, opening state, role instructions and admission criteria.
