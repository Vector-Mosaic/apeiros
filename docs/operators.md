# Operating a personal installation

Use [the offline path](reproducing.md) to evaluate Apeiros without
a provider. A local installation is useful when you want to run a **new**
research experiment using your own infrastructure and authorized model
access. All research state starts fresh. The [BSD research edition](https://vmosaic.com/research/bsd)
is a separate publication and cannot be resumed as an operator workspace.

## What the portable edition supports

| Capability | How to exercise it |
| --- | --- |
| Review, revision, persistence and retrieval | [Core demo](reproducing.md#2-reproduce-the-review-and-handoff) with scripted participants |
| A new, inactive BSD or Collatz scientific foundation | [Core preparation](../systems/mathematical_research/packages/research_core/README.md) without provider or Host |
| Launch, Persistent-turn continuation, directions and pause | [Host integration tests](../systems/workstation_control/services/rh-mission-host/README.md#exercise-the-full-lifecycle-offline) using scripted provider sessions |
| An operator-run BSD or Collatz Mission | [Host install guide](../systems/workstation_control/services/rh-mission-host/README.md#decide-whether-to-run-a-live-experiment) for the pinned solo Persistent runtime |
| Additional local methods | [Calculation kit](../systems/mathematical_research/packages/research_calculations/README.md), [Lean](../systems/mathematical_research/packages/research_lean/README.md), [Discovery](../systems/mathematical_research/services/research-discovery/README.md) and [optional models](../systems/mathematical_research/packages/research_embeddings/README.md) have their own setup |

The [research instructions](systems/mathematical_research/Instructions/AGENTS.md)
and [organization chapters](systems/mathematical_research/Mission_Organization.md)
explain the broader design. A participant only has the tools, datasets
and permissions actually available in its installation. The portable
installation leaves site-specific services, preinstalled numerical packages,
research corpora, GPU execution and private administration outside the
default configuration. A reference to a capability establishes no grant
to use or acquire it.

## Make a deliberate launch decision

**Running model-generated commands carries real risk and can cost money.**
Use a dedicated, isolated machine. Keep the builder, installer and
unprivileged participant service separate. Keep private data, unrelated
credentials and other users' workloads away from the experiment. A digest
cannot establish that a program, repository, model response or mathematical
argument is trustworthy. Review the source, set an appropriate local
security and cost policy, and make sure you can observe and stop the work.

1. **Test the code you intend to run.** Use a clean checkout. Confirm the
   [offline lifecycle](reproducing.md#4-exercise-the-host-and-participant-lifecycle)
   and the [native Codex build and checks](../systems/workstation_control/ops/native_codex/README.md).
   Agreement with an offline provider fixture leaves live access untested.
2. **Confirm compatibility privately.** The supported live route uses the
   pinned Codex `0.177.4` source with seven patches and a solo
   `gpt-6.3-astra` profile at **Persistent** reasoning effort for both
   participants and helpers, driven by Apeiros-owned turn continuation
   (native Codex Goal scheduling is retired in v1.0.0). Availability and
   permitted use depend on your provider and account. The pinned import
   rejects incompatible metadata. Use only your authorized local catalog.
   Keep credentials out of the checkout, build input, installer and logs.
3. **Follow the [Host installation guide](../systems/workstation_control/services/rh-mission-host/README.md#prepare-the-catalog).**
   It gives the commands in order for catalog import, verification, private
   assembly, sealing, initialization (selecting either
   `project.birch_swinnerton_dyer` or `project.collatz`), dry runs, sandbox
   testing and activation. Keep the sealed release separate from all writable
   state. The administrator installs reviewed files. The service never runs as
   root.
4. **Review the stopped opening.** `prepare-host` creates local runtime
   inputs (including both BSD and Collatz model projections) under
   `.apeiros-build/host/`. It makes no workspace. From the sealed release,
   `init --dry-run` checks local inputs and paths. `init` creates a
   separate, inactive workspace at scientific commit 2. Its writer is
   quiescent. The Host dry run reports file readiness and takes no lease.
   It cannot tell whether an account has quota or whether a model will answer.
5. **Start only when prepared to supervise the run.** The live start
   command requires `--allow-provider-requests`. It may immediately
   consume quota or incur costs. The Host can launch multiple participant
   processes and those processes can use helpers. A solo executive profile
   still permits concurrent research.

## Optional Discovery readers

Leave all Discovery environment variables unset unless you operate dedicated
read-only sockets outside worker sandboxes:

- `RH_RESEARCH_DISCOVERY_SOCKET`: project-local Discovery reader socket.
- `RESEARCH_SHARED_LIBRARY_SOCKET`: external-only shared mathematical library reader socket.
- `RESEARCH_ARCHIVE_SOCKET` + `RESEARCH_ARCHIVE_TARGET_PROJECT_ID`: optional read-only prior scientific archive (`mission-archive`) scoped strictly to the named project.

## Stop and recover deliberately

Use the [operator commands](../systems/workstation_control/services/rh-mission-host/README.md#start-observe-and-stop)
from the same service identity and configuration. Request a pause, record
its operation ID, check status and wait for the hold to take effect. For
an interrupted control call, inspect that original operation first. Keep
all independent holds. A process shutdown alone gives no durable pause.
Restarting without a hold can resume chargeable work.

| Problem | Appropriate response |
| --- | --- |
| No compatible model or private catalog | Continue offline. Select a compatible authorized environment before trying the live route. |
| Startup fails before any workspace exists | Inspect the reported source identity, file owner, digest or permissions. Prepare the same reviewed inputs in a fresh destination. |
| Initial creation stops after the first scientific commit | Use the original sealed release and workspace. Follow the Host guide for `init --resume --dry-run` and `init --resume`. These commands only cover the initial opening. |
| Service stops during research | Preserve the original workspace, control state, goals, account home and installed revision. Reconcile the prior operation, turn cooldowns and holds before starting that service again. |
| Usage exhausted | Check the account's own capacity and applicable terms. Respect holds and provider restrictions. This release contains no account rotation service. |
| Suspected disclosure or tampering | Stop affected work, restrict access, revoke affected access through its provider and investigate from trusted inputs. Keep private observations out of public issues. |

Keep scientific and operational status separate. A resumed process can
still have an unresolved assignment. An admitted intermediate result can
still be mathematically wrong. Read the underlying statement, assumptions,
evidence and objections before relying on it.
