[Private operational or separate-project material omitted.]

# Cumulative research implementation verification

## Purpose and authority

This is the worker-facing execution contract for source review and isolated
structural verification of the accepted cumulative-research implementation.
It does not define scientific policy, replace the existing Store or Runner,
or authorize behavioral qualification or production introduction.

[Private operational or separate-project material omitted.]

The coordinator owns integration, source repair, checkpointing, staging
operations and the final workstream disposition. Workers share the checkout and must
preserve all source and unrelated changes. A review finding is not authority
to repair it or expand the workstream.

[Private operational or separate-project material omitted.]

[Private operational or separate-project material omitted.]

## Required assignment

Each item supplies `unit`, `source_commit`, and `source_paths`; a staging item
also supplies `verification_selection`. Direct review returns findings to the
coordinator; it requires no sealed-output directory. A separately selected
Runner assignment uses its own sealed-output descriptor. The source
commit must be an exact pushed 40-character Git revision, not a moving branch.
Read the assigned revision through Git when the working file differs; do not
checkout, stash, reset, create a worktree, or assume the dirty checkout is the
assigned candidate. Report any source binding uncertainty.

Supported units are `publication_and_basis`, `retrieval_and_continuity`,
`staging_structural`, and `structural_disposition`. One worker executes one
assigned unit. This is ordinary implementation review and deterministic
verification, not a clean-room independence claim or a model-bearing research
experiment.

## Source-review method

[Private operational or separate-project material omitted.]

For `retrieval_and_continuity`, follow the complete initial Host request,
independent scientific Context, root and selected-source qualifications,
nonrecursive treatment exposure, all root/delegated search families and scopes,
index maintenance/bootstrap/audit, ordinary and interrupted succession, and
historical-advisory/formal boundaries. Inspect preparation and traversal cost,
not only returned byte counts. Distinguish full affected-owner work and
explicit historical audit/bootstrap from routine unrelated-history growth.

[Private operational or separate-project material omitted.]

## Staging structural unit

The coordinator retains staging operator authority in the current direct
execution. A future explicit `staging_structural` worker assignment may delegate
only the exact pushed candidate and deterministic selection. Read the owning
[RH staging runbook](../../workstation_control/Operations/remote-host_RH_Staging.md)
before operating its controls. This is not Runner setup authority.
If the assignment supplies `provider_configuration_path`, set the owning
helper's `remote-host_CLOUD_SECRETS_ENV_FILE` override to that path. Never open or
display its raw contents or credentials; use only the helper's redacted outputs.

[Private operational or separate-project material omitted.]

Use only supported `scripts/tools/rh_staging.py` operations. Existing staging
candidate installation and necessary deterministic service lifecycle are
authorized; no autonomous research, provider calls, production setup reads or
imports, production migration/binding/deployment, new infrastructure, arbitrary
remote shell, root bootstrap bypass, or unapproved controller update is allowed.
Missing verification/catalog/report/update capability is an exact blocker,
not permission to substitute production or heavy local execution.

The earlier `installation_baseline` selection performed fresh status,
exact-source preparation and installation through the existing controller,
and readback of its then-fixed legacy tests. Current candidate installation
also executes the fixed cumulative catalog described below. It does not
activate or start the candidate. Keep the legacy build/import/recovery results
separate from the cumulative results. The legacy catalog's explicitly
prescribed live-composition skip remains an unrun property, not a pass.

The `cumulative_structural` selection requires an actually supported fixed
cumulative suite and bounded report route; it must block if those capabilities
or the needed controller-update authority are unavailable. Execute the assigned
structural selectors against the authenticated candidate archive before
immutable release publication, through the existing staging installer. Require actual
execution of selected tests, including opt-in growth cases; skips are not
passes. Preserve real exit status, failures, fault-injection
results, synthetic migration/restore cuts, actual index/preparation/traversal
counts across pages, initial-request size, full affected-Context costs, child
and maintenance costs, and explicit unmeasured properties. Do not claim
Delta-local storage or restored research behavior from these measurements.
Leave the staging service stopped and provider-isolated unless the coordinator
explicitly assigns another safe final state. Clean only exact task-owned
disposable data through the owning supported route.

## Integrated disposition

The `structural_disposition` unit reads its explicitly assigned review/test
outputs and source revision. Classify each material claim as source-reviewed,
structurally demonstrated, failed, blocked, or unrun. Identify concrete remaining
repairs and verification; do not promote structural success into behavioral
evidence or production authority. Behavioral fixture readiness, actual behavioral
qualification, and production introduction are separate dispositions.

## Output and procedural status

Direct execution reports the exact source and integrated findings in the
existing system Status/Testing owners and visible response, using the staging
controller's retained result for actual execution evidence. It creates no
parallel output ledger. For a separately selected Runner assignment, write
only `result.json` within its sealed-output directory, plus Runner-required
`status_report.json`. That result contains `unit`, exact
`source_commit`, `review_result` (`passed` or `needs_attention`), `findings`
with exact source/evidence locations and smallest corrections, `checks_performed`,
`unrun_or_blocked`, and `cost_findings`. Include actual commands and outcomes
when executed, without secrets, raw scientific captures, or unrelated logs.
The output is review evidence, not a new memory authority or completion ledger.

A Runner worker reports procedural `completed` after performing its assigned unit and
writing its output/status, even when the result needs attention. Use procedural
`blocked` only when unreadable/missing required inputs, unsafe output binding,
unavailable authorized execution, or a contract conflict prevents the assigned
unit. Do not repair source, operate Runner, send instructions to live tasks,
promote results, commit/push, or delete sibling outputs. The coordinator retains
semantic acceptance and closeout responsibility.
