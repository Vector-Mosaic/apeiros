# Research Attempt Adapter

This internal Workstation Control package owns concrete research Attempt
identity, lifecycle, provider references, cancellation, fencing, retry, and
restart reconciliation. It is an execution adapter, not a research scheduler,
Mission coordinator, mathematical evidence authority, or proof-state writer.

The SQLite journal is append-only. An Attempt is persisted before a provider
can be called. Ambiguous launch or cancellation effects become `unknown`, block
blind retry, and may only be inspected by reconciliation. A semantic retry is
allowed only after a known failed or cancelled Attempt; it retains a
byte-identical binding digest and receives a new Attempt ID and sequence.

SQLite stores only bounded identifiers, safe lifecycle metadata, digests, and
absolute paths. Prompt and output bodies remain in caller-owned/provider-owned
files. Restart recovery never launches work.

`CodexExecProvider` invokes only the noninteractive CLI boundary using
`codex exec`, JSON output, ephemeral state, and the read-only sandbox. It never
uses Desktop/UI automation or the dangerous sandbox bypass. Unit tests use the
fake provider or subprocess stubs and never launch real Codex.
