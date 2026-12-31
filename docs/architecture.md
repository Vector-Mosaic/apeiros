# Architecture: the life of an argument

Apeiros is built around a question that survives its author. If a reviewer
objects to revision 3, a later researcher must be able to recover **revision
3**, see the exact objection, and tell whether a change of hypothesis addresses
it. Resuming a chat alone cannot answer that question.

The [short demonstration](reproducing.md) exercises one path through the
architecture offline. The [BSD research edition](https://vmosaic.com/research/bsd)
(97,152 scientific commits; [DOI 10.5281/zenodo.25436450](https://doi.org/10.5281/zenodo.25436450))
shows what accumulated across 30 days of autonomous operation. Scientific commit
numbers in either record belong to that workspace. Git commits identify the
software and its tracked project charters.

```mermaid
flowchart TD
    Charter["Project charter (BSD or Collatz) and role instructions"] --> Host
    Operator["Local operator"] --> Host["Mission Host · TypeScript"]
    Host <-->|"Persistent turns, openings and tools"| Workers["Participants and helpers"]
    Workers <-->|"local work"| Calc["Programs, receipts and checks"]
    Host <-->|"requests with participant identity"| Bridge["Python bridge"]
    Bridge --> Core["Research Core · authority, comparison and transitions"]
    Core --> Store["Store · SQLite writer and evidence files"]
    Store <-->|"inside a write"| Native["Native index · Rust and C"]
    Store -->|"authorized revisions"| Discovery["Grouped hybrid Discovery · Rust + optional CUDA"]
    Discovery -->|"hits, continuations and source reads"| Core
```

## 1. Give work a durable owner

The [BSD charter](../systems/mathematical_research/projects/birch_swinnerton_dyer/README.md)
and [Collatz charter](../systems/mathematical_research/projects/collatz/README.md)
fix their scientific targets. A Mission is a continuing attempt to resolve a
charter. An executive with project-wide responsibility, called
[Role1](systems/mathematical_research/Instructions/executive/role1/AGENTS.md),
opens investigations and assigns responsibility. An
[investigation executive](systems/mathematical_research/Instructions/executive/investigation/AGENTS.md)
directs a sustained line of inquiry, creates assignments, coordinates
calculations and redirects effort as the mathematics develops. A
[researcher](systems/mathematical_research/Instructions/Researcher.md)
develops a specific argument. A [helper](systems/mathematical_research/Instructions/Helper.md)
works within its parent's responsibility.

An assignment, a participant, a running execution, and a model thread are
distinct identities. In the [demonstration](../tools/demonstrate.py), look
at `Scenario.launch`. A launch becomes an authorized dispatch. Core then
binds an execution and thread to it. Every later operation carries the actual
participant binding. The [organization rules](../systems/mathematical_research/packages/research_core/research_core/mission_organization.py)
derive permitted changes from the current record at commit time. A past
response cannot authorize unrelated future changes.

When an approach fails, the investigation executive can immediately
redirect the same researcher. The executive and Role1 both look for
appointments that no longer serve the Mission. The executive sends a
recommendation with reasons to Role1 and keeps the team working. Role1
personally considers other uses for the researcher's experience across
the Mission. Only Role1 may end the appointment, including through a
parent assignment, or prepare and transfer a replacement. Either Role1
or the responsible executive may temporarily suspend and resume an
assignment for a specific reason with a clear condition for resumption.

### Who takes over when a team is overloaded?

In a Collatz Mission the [Host](../systems/workstation_control/services/rh-mission-host/src/participant-host.ts)
checks the current organization before moving supervision. With 76 ordinary
researchers the [planner](../systems/workstation_control/services/rh-mission-host/src/participant-team-balance.ts)
targets eight supervising teams. A lead may be recovering an interrupted
turn, or a family may have work that cannot safely move. The Host can leave
that part of the plan pending and rebalance elsewhere. Core checks the
proposed changes against the current records before committing them.

[Replay the scenario](reproducing.md#replay-a-change-of-supervision).
The rehearsal moves 31 assignments. Four leads finish with nine researchers
each and four with ten. The previous lead loses authority over the moved
work. The new lead gets the current assignment, and the researcher keeps
the original thread. The rehearsal separately checks that two suspended
participants and an independent opening stay untouched.

[Executive coverage](../systems/workstation_control/services/rh-mission-host/src/participant-executive-coverage.ts)
connects the recorded assignments to their holders' current activity. A
[separate record](../systems/workstation_control/services/rh-mission-host/src/participant-scientific-reading.ts)
tracks which pages of changes a query returned to Role1. If the query
returns records 21–30 after 1–10, the missing interval 11–20 still matters.
Returning a page establishes neither comprehension nor a decision.

### Start with an independent formulation

Since v1.0.0, Role1 and investigation executives can also open fresh work with
**independent `formulate_first` openings** ([`participant-opening.ts`](../systems/workstation_control/services/rh-mission-host/src/participant-opening.ts)).
The Host previews the exact opening context and binds its SHA-256 digest before
delivery, letting a new participant form its own mathematical view before
calling `orient` to inspect inherited Strategy and Context.

Read the [research method](systems/mathematical_research/Research_Method.md)
for how to choose and pursue a question. The [organization design](systems/mathematical_research/Mission_Organization.md)
describes the division of responsibility. The [operator guide](operators.md)
identifies the parts enabled in this release.

## 2. Separate model execution from scientific authority

The [Host](../systems/workstation_control/services/rh-mission-host/README.md)
supervises participant sessions without deciding mathematical direction.
Since v1.0.0, **Apeiros-owned Persistent-turn continuation**
([`participant-continuation.ts`](../systems/workstation_control/services/rh-mission-host/src/participant-continuation.ts)
and [`apeiros-research.ts`](../systems/workstation_control/services/rh-mission-host/src/apeiros-research.ts))
has replaced native Codex Goal scheduling. The Host controls continuation
for participants running ordinary Persistent turns.

- The Host checks `managedContinuation = "compare_and_start_v1"` on the native
  runtime and binds every successor turn to the exact root `executionId`,
  `custodyId`, and predecessor `turnId` so stale or racing triggers fail closed.
- After an ordinary reply the Host continues work under the current mandate.
  A continuing root can read `status` or acknowledge the default with
  `continue`. Neither call is required. A researcher who needs a decision
  contacts the responsible executive and pursues other useful mathematics
  in the meantime. Old `wait` and `finish` receipts remain historical
  evidence. Neither action is available. Operational holds still apply.
- The Host distinguishes a completed reply from a completed assignment.
  [Repeated replies](../systems/workstation_control/services/rh-mission-host/src/repeated-reply.ts)
  give a local signal. [Activity summaries](../systems/workstation_control/services/rh-mission-host/src/research-activity.ts)
  separate primary and helper activity. Neither signal grades the mathematics.
- Exhausted provider sampling errors (`429`, `502`/`503`/`504`, overload) emit
  typed `samplingFailure` receipts whose retry/cooldown deadlines survive Host
  restarts without drifting.

The first Collatz charter selects two event threads for each individual
App Server and receives its instructions through the Host. This affects the
asynchronous dispatcher only. It leaves concurrent calculations and provider
policy separate. The selector checks both the project ID and the Mission ID.

The [native runtime](../systems/workstation_control/ops/native_codex/README.md)
extends pinned upstream OpenAI Codex `0.177.4` with seven audited patches for
dynamic tool inheritance, managed participant control, helper family custody,
conditional turn fencing, reasoning-policy enforcement, and recovery.

The [bridge](../scripts/tools/rh_mission.py) passes each operation and its
binding into [Core](../systems/mathematical_research/packages/research_core/README.md).
The [Store](../systems/mathematical_research/packages/research_core/research_core/workspace_store.py)
checks the request against current state, journals it, and executes a
serialized scientific write. Many calculations or conversations can run in
parallel; their writes must agree on what changed and which earlier revisions
justified it.

## 3. Make an objection specific enough to survive a handoff

A candidate combines an exact statement, mechanism, scope, and limitations.
An admission case names a particular revision by identifier and digest.
The [reviewer](systems/mathematical_research/Instructions/Restricted_Review.md)
receives a formal grant for that assignment. The first review in the
demonstration tests the author's attempt to use someone else's grant and
verifies the specific permission failure.

For the stronger cube question the first reviewer records a material
objection (`gcd(9,12)=3` and `gcd(10,12)=2`). Nothing enters the intermediate
claim index. The second candidate cites both exhaustive searches and their
exact report digest. A new reviewer evaluates that exact submission. The
[commit-time authority](../systems/mathematical_research/packages/research_core/research_core/intermediate_admission_authority.py)
admits a bounded claim for later participants while verifying there was no
complete-result or public effect.

A separate [complete-claim process](../systems/mathematical_research/packages/research_core/research_core/complete_claim_admission.py)
governs purported solutions of the project target itself, requiring independent
triage, review, and a separate admitter. Passing internal review conveys
neither mathematical certainty nor permission to publish. The
[research protocol](systems/mathematical_research/Operations/Research_Protocol.md)
and [vocabulary](systems/mathematical_research/Vocabulary.md) define these
distinctions.

### How a result travels between investigations

A researcher can send a specific colleague an exact reference, a possible
use and what remains uncertain. The [researcher instructions](systems/mathematical_research/Instructions/Researcher.md)
encourage a recipient to try the argument while its author keeps working.
If it fails at a particular step, the recipient can ask for a weaker claim
that would still suffice. The lead need not relay the conversation.

When an estimate is consequential, the [comparison reader](../systems/mathematical_research/packages/research_core/research_core/scientific_comparison.py)
can put the cited premise beside deductions that use it. A colleague can
challenge a specific inference before anyone files a formal case. The reader
exposes recorded links. Choosing a useful connection and judging the
reasoning remain research decisions.

### Who needs to know when a premise changes?

Suppose an application cites the first version of a lemma. Its author later
withdraws that version and proposes a repair. The citation still resolves to
the version actually used. The reader can see its current standing and follow
the separate repair. The [connection reader](../systems/mathematical_research/packages/research_core/research_core/scientific_connections.py)
preserves the direction and location of each reference. The [change reader](../systems/mathematical_research/packages/research_core/research_core/decision_attention.py)
can follow the earlier version to records that use it.

The [Host](../systems/workstation_control/services/rh-mission-host/src/participant-decision-delivery.ts)
distinguishes a declared dependency, a supporting argument and a historical
mention. It routes a relevant change to current holders and, for selected
objections and dependencies, their supervisors. A citation alone stays
available for inspection. A fresh independent opening and a formal review
have separate rules. A receipt records delivery. Deciding whether the
objection invalidates a particular inference remains mathematical work.

[Supervision can move](../systems/workstation_control/services/rh-mission-host/src/participant-supervision.ts)
while a researcher retains the same work. A change of researcher uses
succession instead. [Run the delivery tests](reproducing.md#follow-a-correction)
to inspect both the notices and the cases in which they stay quiet.

## 4. Structured memory, comparison, and grouped hybrid Discovery

The [native index](../systems/mathematical_research/packages/research_core/native_index_engine/src/lib.rs)
maintains derived structures inside Store transactions. Its local shared
library is selected by path and SHA-256 digest.

Beyond exact handle reads, the system supports structured scientific comparison and
contribution tracing inside Core:

- [`scientific_comparison.py`](../systems/mathematical_research/packages/research_core/research_core/scientific_comparison.py)
  supports `mode: "compare"` to compare hypotheses, premises, and limitations
  across exact revisions.
- [`contribution_retrieval.py`](../systems/mathematical_research/packages/research_core/research_core/contribution_retrieval.py)
  supports `mode: "contributions"` to trace a participant's authored revisions
  or incoming references to a construction.

The [Discovery service](../systems/mathematical_research/services/research-discovery/README.md)
([`search.rs`](../systems/mathematical_research/services/research-discovery/src/search.rs),
[`transport.rs`](../systems/mathematical_research/services/research-discovery/src/transport.rs),
and Core's [`discovery_collections.py`](../systems/mathematical_research/packages/research_core/research_core/discovery_collections.py))
provides a separate, read-only derived search layer with no scientific write
authority. Grouped queries span all enrolled collections—`project`,
`shared-library`, and optional read-only `mission-archive`—returning per-reader
rankings, cursors, exact source reads, and optional hybrid vector retrieval
(AVX-512 `VPOPCNTDQ` binary-quantized CPU scoring and token-shaped CUDA batching
when embedding inference is configured).

## 5. Recover the work and check its scope

The demo releases its writer and reopens the workspace. A new participant
requests `canonical:claims/claim.demo-cube-collisions@1`. Core returns the
same claim reference and digest. With Discovery enabled, the reader locates
`4,342,914` in the derived index and rereads the exact source passage while the
scientific commit remains unchanged.

| Interruption | What survives | Where to inspect |
| --- | --- | --- |
| A model turn stops or fails | The Host reconciles turn custody, sampling cooldowns, and helper families before starting the next Persistent turn | [`participant-continuation.ts`](../systems/workstation_control/services/rh-mission-host/src/participant-continuation.ts) · [`participant-helper-recovery.ts`](../systems/workstation_control/services/rh-mission-host/src/participant-helper-recovery.ts) · [Host lifecycle tests](../systems/workstation_control/services/rh-mission-host/README.md#exercise-the-full-lifecycle-offline) |
| A numerical job stops | The program verifies completed ranges against inputs and resumes unfinished work | [Checkpoints and exhaustive example](../systems/mathematical_research/packages/research_calculations/README.md) |
| A proposed result fails | The earlier statement and objection remain available for successors to compare and repair | [Worked research episodes](../examples/README.md) · [Correction and composition](systems/mathematical_research/Research_Method/Composition_And_Correction.md) |

`rh` in older filenames and commands comes from the original Riemann Hypothesis
project. The current Host launch supports both the BSD and Collatz charters.
Adding another research target requires defining and testing its scientific
target, opening state, role instructions, and admission criteria.
