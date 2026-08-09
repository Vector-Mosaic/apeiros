[Private operational or separate-project material omitted.]

# Research Workspace Data

## Authority boundary

Workspace data is non-authoritative. It may record research objectives,
mathematical content, Candidates, Evidence, reviews, and proposed canonical
deltas, but only the canonical RH writer can change mathematical truth after a
valid Admission Decision.

Workstation Control owns raw Attempt lifecycle, provider interaction, process
telemetry, execution journals, and sealed result artifacts. The workspace
stores only semantic bindings and Evidence interpretation.

## Physical layout

One workspace root contains:

- one SQLite database owned by a single fenced writer;
- one Evidence content-addressed store with staging and quarantine;
- task-owned backup, restore, recovery, and closeout material;
- references to Workstation-owned Attempt journals and artifacts.

Paths are canonicalized and bound to the workspace identity. Git worktrees,
synchronized/network-like locations, `artifacts/**`, escapes, symlinks, and
reparse points are rejected for state roots.

The retained Card 11 observer root is quiesced and is not a Mission root.

## Immutable identity families

The workspace stores immutable revisions and current heads for:

- Project;
- Mission;
- Proof Program;
- Discovery Branch;
- Strategy Item;
- Context Manifest;
- Research Session;
- Candidate;
- Evidence Item;
- Admission Case and review role.

Revisions link exact predecessors. A projection or head is a current selector,
not a replacement for immutable history.

## Mission and authority records

Mission schema v4 records:

| Field | Meaning |
|---|---|
| `coordination_mode` | Exactly `bounded_autonomous_control`. |
| `authority_source_ref` | Stable identity of the effective owner or system authority source. |
| `mode` | `owner_root`, `system_root`, `owner_expansion`, `system_expansion`, or `restrictive_descendant`. |
| `parent_authorization_id` | Exact ancestor for expansions and restrictive descendants. |
| `authorization_id` | Authorization selected by a Mission revision. |
| `allowed_program_ids`, `allowed_branch_ids`, and `allowed_actions` | Mathematical and operational scope. |
| `allowed_tools`, `allowed_providers`, and `allowed_network_scopes` | External execution envelope. |
| `resource_ceilings` and `expires_at` | Finite resource and time envelope. |

Authority ancestry is immutable. Effective rights derive from the whole valid
chain. A restrictive descendant cannot add or restore a right.

## Context and Session records

Context records:

- exact included references and reasons;
- known omissions and reasons;
- allowed retrieval and expansion;
- provenance and independence restrictions;
- byte/reference budgets;
- circularity and target-strength guards;
- invalidation conditions and expansion history.

A Session record binds one semantic role and exact question to Mission,
Strategy, Branch, Candidate, Context, output, resource, invalidation, and retry
semantics. Settlement records the exact Evidence disposition and aggregate
resource use once.

## Attempt bindings

The versioned Session intent and result envelope bind:

- Mission revision and `authority_source_ref`;
- Session and semantic work-unit identity;
- exact source and working location;
- provider/model profile;
- tools, network, filesystem, and resource policy;
- input artifacts and expected outputs;
- Workstation Attempt identity, provider fence, and retry lineage;
- terminal state, effect certainty, sealed artifact identities, and resources.

The workspace does not duplicate raw journal or provider state. It records the
verified binding, current reconciliation disposition, and whether the result
is eligible to settle the Session.

## Evidence and Candidate records

Evidence installation state and semantic availability are separate.
`installed_pending_metadata` content is not ordinarily readable. Availability
requires committed metadata and closure plus a store-issued verified-read
handle rechecked at use time.

Evidence metadata includes subject, scope, strength, provenance, independence
disclosures, limitations, and non-inferences. Equal content digests do not
merge those meanings.

Candidate records contain exact objects, statements, hypotheses,
normalizations, dependencies, component Evidence, objections, gaps,
circularity risks, smallest falsifiers, genealogy, and claimed scope.
Candidate-local identities never become canonical by reference.

## Control and recovery records

Append-only auxiliary records include:

- writer epochs and project commits;
- command and idempotency results;
- resource reservations and settlements;
- alerts, holds, acknowledgements, and resolutions;
- research-control and operator-control transitions;
- backup, restore, recovery, migration, and closeout;
- Campaign compatibility observation;
- Admission preparation and canonical rebind evidence.

Unknown-effect state remains explicit. Recovery reads and reconciles; it never
launches. Retry records preserve lineage and use a new Attempt identity.

## Retention and migration

Canonical evidence references and Card 11 assurance records remain retained at
their exact scope. A backup is not a live root. Restores remain side-by-side and
read-only before explicit takeover.

Any obsolete parallel data is inventoried across databases, backups, artifacts,
and external consumers. Generically useful records are migrated into the
families above. Obsolete records and their schemas, code, tests, targets,
generated routes, artifacts, and caches are deleted; no disabled duplicate is
retained.

## Current boundary

Data models and bindings do not prove a complete autonomous runtime. Current
implementation evidence lives in [Status](Status.md) and
[Testing](Testing.md). No real RH Mission or autonomous Admission transaction
is active.
