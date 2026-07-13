[Private operational or separate-project material omitted.]

# Mathematical Research Data

## Authority and relationships

| Relation category | Target | Edge | Grounding role | Significance / reason |
|---|---|---|---|---|
| Owning system index | `docs/systems/mathematical_research/INDEX.md` | node_listed_in_index | scope_authority | Routes data ownership through the system entrypoint. |
| Canonical state | `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` | evidence_for | current_truth | This tracked document owns structured RH research state. |
| Active campaign packet | `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md` | evidence_for | current_truth | This tracked document owns the current campaign instance, not mathematical truth. |
| Data contract | `systems/mathematical_research/contracts/schemas/research_state.schema.json`; `docs/systems/mathematical_research/Contracts.md` | constrained_by | current_truth | Schema and contract define record families and versioning. |
| Migration runbook | `docs/systems/mathematical_research/Operations/Migrations.md` | depends_on | current_truth | Migrations govern future state-version changes. |
| Artifact policy | `docs/instructions/repo_organization/artifacts_policy_v1.md`; `artifacts/README.md` | constrained_by | policy_authority | Repo policy keeps generated and raw research material non-authoritative. |

## Canonical data

The RH project uses one tracked JSON document containing:

- project metadata and status vocabularies
- canonical objects and proof obligations
- theorem DAG nodes and edges
- claims, counterexamples, sources, and audit receipts

The transaction boundary is the whole document. A dependency, verdict,
citation, or target edit must leave every cross-reference valid in the same
change.

## Active operational data

The single tracked campaign packet freezes current coordination data: baseline
hashes, one campaign-local branch scope, route-relative transfer judgments,
prospective predictions or an explicit waiver, a closeout table, method lanes,
budgets, gates, and ignored output paths. It references canonical IDs but does
not copy or replace their mathematical definitions. The transfer audit is a
current-campaign view over canonical records, not a historical evidence shelf,
branch database, or second ledger. The packet is overwritten between completed
campaigns; Git history and tracked receipts retain provenance.

## Documentation data

Canonical long-form system intent and current truth live under
`docs/systems/mathematical_research/**`. The tracked audit receipt is a
point-in-time evidence summary; it does not replace current state.

## Non-authoritative data

Raw ZIPs, extracted assistant working notes, prompts, full reports, campaign
discovery cards, assembly logs, virtual environments, caches, and generated
check output remain ignored under `artifacts/**` or local environment paths.
They may be cited by a SHA-256 record but cannot be loaded as canonical state.
Worker-reported transfer compliance, prediction results, and knowledge deltas
remain non-authoritative card data until independently audited and promoted.
Campaign closeout must dispose every atomic result before any independently
audited subset is promoted into a tracked receipt or transactional state edit.

The initial bundle ZIP hash is:

```text
c5a952c916c664c1074c164def0383f51e38a3a286254cc45ec9b0bcf69572fc
```

## Retention and privacy

Tracked state contains public mathematical claims and literature metadata, not
secrets or personal datasets. Preserve source hashes and audit dates when raw
artifacts are moved or aged out locally.
